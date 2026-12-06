#pragma once
#include "llama.h"
#include <memory>
#include <string>
#include <vector>

namespace lemonmesh {
struct Verification {
    size_t accepted = 0;
    std::vector<llama_token> emitted;
    bool terminal = false;
};

// Experimental single-owner, single-sequence greedy verifier. Not thread safe.
// Native failures poison the session; reset() is required before further use.
class GreedyVerifier {
public:
    static constexpr size_t max_draft = 8;
    static constexpr size_t context_size = 512;
    explicit GreedyVerifier(const std::string & model_path);
    std::vector<llama_token> tokenize(const std::string & text) const;
    void reset(const std::vector<llama_token> & prompt);
    void synchronize(const std::vector<llama_token> & tokens);
    void clear();
    std::vector<llama_token> generate(size_t count);
    Verification verify(const std::vector<llama_token> & draft, size_t output_budget);
    size_t position() const { return committed.size(); }
    llama_pos kv_tail() const;
    bool terminal() const { return ended; }
    bool is_eog(llama_token token) const;
    int vocab_size() const;
    size_t decode_calls() const { return calls; }
    size_t decoded_tokens() const { return evaluated; }
private:
    std::unique_ptr<llama_model, decltype(&llama_model_free)> model{nullptr, llama_model_free};
    std::unique_ptr<llama_context, decltype(&llama_free)> ctx{nullptr, llama_free};
    const llama_vocab * vocab = nullptr;
    std::vector<llama_token> committed;
    llama_token next = -1;
    bool poisoned = true;
    bool ended = false;
    size_t calls = 0;
    size_t evaluated = 0;
    void ready() const;
    void decode(const std::vector<llama_token> & tokens, size_t start, bool all_logits);
    llama_token argmax(int output_index) const;
};
}
