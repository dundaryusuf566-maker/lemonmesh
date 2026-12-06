#include "greedy_verifier.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace lemonmesh {
GreedyVerifier::GreedyVerifier(const std::string & model_path) {
    auto mp = llama_model_default_params();
    mp.n_gpu_layers = 0;
    model.reset(llama_model_load_from_file(model_path.c_str(), mp));
    if (!model) throw std::runtime_error("Model load failed");
    vocab = llama_model_get_vocab(model.get());
    auto cp = llama_context_default_params();
    cp.n_ctx = context_size;
    cp.n_batch = context_size;
    cp.n_ubatch = context_size;
    cp.n_seq_max = 1;
    cp.n_outputs_max = 32;
    cp.n_outputs_max_per_seq = 32;
    cp.n_threads = cp.n_threads_batch = 6;
    cp.offload_kqv = false;
    cp.op_offload = false;
    ctx.reset(llama_init_from_model(model.get(), cp));
    if (!ctx) throw std::runtime_error("Context creation failed");
}

int GreedyVerifier::vocab_size() const { return llama_vocab_n_tokens(vocab); }
bool GreedyVerifier::is_eog(llama_token token) const { return llama_vocab_is_eog(vocab, token); }
llama_pos GreedyVerifier::kv_tail() const { return llama_memory_seq_pos_max(llama_get_memory(ctx.get()), 0); }

std::vector<llama_token> GreedyVerifier::tokenize(const std::string & text) const {
    int count = llama_tokenize(vocab, text.data(), (int)text.size(), nullptr, 0, true, true);
    if (count >= 0) throw std::invalid_argument("Prompt must tokenize to a nonempty sequence");
    std::vector<llama_token> tokens(-count);
    count = llama_tokenize(vocab, text.data(), (int)text.size(), tokens.data(), (int)tokens.size(), true, true);
    if (count <= 0) throw std::runtime_error("Tokenization failed");
    tokens.resize(count);
    return tokens;
}

void GreedyVerifier::ready() const {
    if (poisoned || committed.empty()) throw std::logic_error("Session needs reset");
}

void GreedyVerifier::clear() {
    poisoned = true;
    llama_memory_clear(llama_get_memory(ctx.get()), true);
    committed.clear();
    next = -1;
    ended = false;
}

llama_token GreedyVerifier::argmax(int index) const {
    const float * logits = llama_get_logits_ith(ctx.get(), index);
    if (!logits) throw std::runtime_error("Missing target logits");
    int best = 0;
    for (int i = 0; i < vocab_size(); ++i) {
        if (!std::isfinite(logits[i])) throw std::runtime_error("Nonfinite target logits");
        if (logits[i] > logits[best]) best = i;
    }
    return best;
}

void GreedyVerifier::decode(const std::vector<llama_token> & tokens, size_t start, bool all_logits) {
    // Deprecated C batch API is deliberately pinned to commit 59b716523.
    auto batch = llama_batch_init((int)tokens.size(), 0, 1);
    batch.n_tokens = (int)tokens.size();
    for (int i = 0; i < batch.n_tokens; ++i) {
        batch.token[i] = tokens[i];
        batch.pos[i] = (llama_pos)(start + i);
        batch.n_seq_id[i] = 1;
        batch.seq_id[i][0] = 0;
        batch.logits[i] = all_logits || i == batch.n_tokens - 1;
    }
    int result = llama_decode(ctx.get(), batch);
    ++calls;
    evaluated += tokens.size();
    llama_batch_free(batch);
    if (result != 0) throw std::runtime_error("Target decode failed: " + std::to_string(result));
}

void GreedyVerifier::reset(const std::vector<llama_token> & prompt) {
    if (prompt.empty() || prompt.size() >= context_size) throw std::invalid_argument("Invalid prompt size");
    for (auto t : prompt) if (t < 0 || t >= vocab_size()) throw std::invalid_argument("Invalid prompt token");
    poisoned = true;
    llama_memory_clear(llama_get_memory(ctx.get()), true);
    decode(prompt, 0, false);
    next = argmax(-1);
    committed = prompt;
    ended = false;
    poisoned = false;
}

void GreedyVerifier::synchronize(const std::vector<llama_token> & tokens) {
    ready();
    if (tokens.empty() || tokens.size() >= context_size) throw std::invalid_argument("Invalid sync size");
    for (auto t : tokens) if (t < 0 || t >= vocab_size()) throw std::invalid_argument("Invalid sync token");
    size_t common = 0;
    while (common < tokens.size() && common < committed.size() && tokens[common] == committed[common]) ++common;
    if (tokens == committed) return;
    // Truncation alone leaves logits from the removed suffix. Re-evaluate the
    // last retained token so next-token logits belong to the synchronized prefix.
    size_t start = common == tokens.size() ? common - 1 : common;
    try {
        if (!llama_memory_seq_rm(llama_get_memory(ctx.get()), 0, (llama_pos)start, -1))
            throw std::runtime_error("Draft KV suffix rollback failed");
        decode(std::vector<llama_token>(tokens.begin() + start, tokens.end()), start, false);
        next = argmax(-1);
        committed = tokens;
        ended = is_eog(tokens.back());
        if (kv_tail() != (llama_pos)(tokens.size() - 1)) throw std::runtime_error("Draft KV position mismatch");
    } catch (...) { poisoned = true; throw; }
}

std::vector<llama_token> GreedyVerifier::generate(size_t count) {
    ready();
    std::vector<llama_token> output;
    try {
        while (output.size() < count && !ended && committed.size() < context_size) {
            const auto token = next;
            decode({token}, committed.size(), false);
            committed.push_back(token);
            output.push_back(token);
            ended = is_eog(token);
            if (!ended) next = argmax(-1);
        }
        return output;
    } catch (...) { poisoned = true; throw; }
}

Verification GreedyVerifier::verify(const std::vector<llama_token> & draft, size_t budget) {
    ready();
    if (draft.empty() || draft.size() > max_draft) throw std::invalid_argument("Draft length must be 1..8");
    for (auto t : draft) if (t < 0 || t >= vocab_size()) throw std::invalid_argument("Invalid draft token");
    if (ended || budget == 0) return {0, {}, ended};
    // Reserve the whole speculative block and one possible correction/bonus.
    if (committed.size() + draft.size() + 1 > context_size) throw std::invalid_argument("Insufficient context capacity");
    try {
        const auto prefix_size = committed.size();
        std::vector<llama_token> predictions{next};
        decode(draft, prefix_size, true); // One actual batched target evaluation.
        for (size_t i = 0; i < draft.size(); ++i) predictions.push_back(argmax((int)i));
        Verification result;
        while (result.accepted < draft.size() && result.emitted.size() < budget) {
            const auto i = result.accepted;
            if (draft[i] != predictions[i]) break;
            result.emitted.push_back(draft[i]);
            ++result.accepted;
            if (is_eog(draft[i])) { result.terminal = true; break; }
        }
        // Remove every rejected or over-budget candidate before committing output.
        if (!llama_memory_seq_rm(llama_get_memory(ctx.get()), 0,
                                 (llama_pos)(prefix_size + result.accepted), -1)) {
            throw std::runtime_error("Target does not support required KV suffix rollback");
        }
        auto new_next = predictions[result.accepted];
        if (!result.terminal && result.emitted.size() < budget) {
            decode({new_next}, prefix_size + result.accepted, false);
            result.emitted.push_back(new_next);
            result.terminal = is_eog(new_next);
            if (!result.terminal) new_next = argmax(-1);
        }
        if (kv_tail() != (llama_pos)(prefix_size + result.emitted.size() - 1))
            throw std::runtime_error("KV position does not match committed output");
        committed.insert(committed.end(), result.emitted.begin(), result.emitted.end());
        next = new_next;
        ended = result.terminal;
        return result;
    } catch (...) { poisoned = true; throw; }
}
}
