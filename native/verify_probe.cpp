#include "greedy_verifier.h"
#include "ggml-backend.h"
#include <algorithm>
#include <fstream>
#include <iostream>
#include <stdexcept>

using lemonmesh::GreedyVerifier;
using Tokens = std::vector<llama_token>;

static void check(bool condition, const std::string & message) {
    if (!condition) throw std::runtime_error(message);
}
static Tokens slice(const Tokens & tokens, size_t begin, size_t end) {
    return Tokens(tokens.begin() + begin, tokens.begin() + end);
}

int main(int argc, char ** argv) {
    if (argc != 4) { std::cerr << "usage: verify-probe BACKEND_DIR MODEL_GGUF REPORT_JSON\n"; return 2; }
    if (std::ifstream(argv[3]).good()) { std::cerr << "Report exists; choose a new path\n"; return 2; }
    std::vector<std::string> passed;
    try {
        ggml_backend_load_all_from_path(argv[1]);
        llama_backend_init();
        {
            GreedyVerifier engine(argv[2]);
            const std::vector<std::string> prompts = {
                "A computer handles a queue of requests by",
                "The steps of a reliable software test are: first,",
                "Once upon a time, a curious traveler discovered"
            };
            for (size_t p = 0; p < prompts.size(); ++p) {
                auto prompt = engine.tokenize(prompts[p]);
                engine.reset(prompt);
                auto reference = engine.generate(24);
                check(reference.size() >= 16, "Reference too short for fixture");
                for (int mismatch : {-1, 0, 2, 3}) {
                    engine.reset(prompt);
                    auto draft = slice(reference, 0, 4);
                    if (mismatch >= 0) draft[mismatch] = (draft[mismatch] + 1) % engine.vocab_size();
                    auto calls = engine.decode_calls();
                    auto result = engine.verify(draft, 16);
                    check(result.accepted == (size_t)(mismatch < 0 ? 4 : mismatch), "Wrong accepted prefix");
                    check(engine.decode_calls() - calls == 2, "Expected one block decode plus one correction/bonus decode");
                    check(result.emitted == slice(reference, 0, result.emitted.size()), "Committed output differs");
                    check(engine.kv_tail() == (llama_pos)(prompt.size() + result.emitted.size() - 1), "Rollback tail mismatch");
                    auto continuation = engine.generate(8);
                    check(continuation == slice(reference, result.emitted.size(), result.emitted.size() + 8), "Post-rollback continuation differs");
                    passed.push_back("prompt_" + std::to_string(p) + "_mismatch_" + std::to_string(mismatch));
                }
                engine.reset(prompt);
                auto limited = engine.verify(slice(reference, 0, 4), 2);
                check(limited.emitted == slice(reference, 0, 2), "Output budget exceeded");
                check(engine.generate(8) == slice(reference, 2, 10), "Budget rollback continuation differs");
                passed.push_back("prompt_" + std::to_string(p) + "_output_budget");

                engine.reset(prompt);
                auto first = slice(reference, 0, 4);
                first[2] = (first[2] + 1) % engine.vocab_size();
                auto result1 = engine.verify(first, 16);
                auto result2 = engine.verify(slice(reference, result1.emitted.size(), result1.emitted.size() + 4), 16);
                Tokens combined = result1.emitted;
                combined.insert(combined.end(), result2.emitted.begin(), result2.emitted.end());
                check(combined == slice(reference, 0, combined.size()), "Successive blocks diverged");
                check(engine.generate(8) == slice(reference, combined.size(), combined.size() + 8), "Multi-block continuation differs");
                passed.push_back("prompt_" + std::to_string(p) + "_successive_blocks");

                for (const Tokens & invalid : {Tokens{}, Tokens{-1}, Tokens{engine.vocab_size()}, Tokens(9, 0)}) {
                    engine.reset(prompt);
                    bool rejected = false;
                    try { engine.verify(invalid, 16); } catch (const std::invalid_argument &) { rejected = true; }
                    check(rejected && engine.position() == prompt.size(), "Invalid input mutated session");
                    check(engine.generate(8) == slice(reference, 0, 8), "Invalid input changed continuation");
                }
                passed.push_back("prompt_" + std::to_string(p) + "_invalid_blocks");
                engine.reset(prompt);
                check(engine.verify(slice(reference, 0, 4), 0).emitted.empty(), "Zero budget emitted tokens");
                check(engine.generate(8) == slice(reference, 0, 8), "Zero budget changed session");
                passed.push_back("prompt_" + std::to_string(p) + "_zero_budget");
                for (size_t size : {size_t(1), GreedyVerifier::max_draft}) {
                    engine.reset(prompt);
                    auto result = engine.verify(slice(reference, 0, size), 24);
                    check(result.accepted == size && result.emitted == slice(reference, 0, size + 1),
                          "Draft length boundary failed");
                    check(engine.generate(8) == slice(reference, size + 1, size + 9),
                          "Boundary continuation differs");
                }
                passed.push_back("prompt_" + std::to_string(p) + "_draft_length_boundaries");
            }
            auto eos_prompt = engine.tokenize("<|im_start|>user\nSay hello. /no_think<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n");
            engine.reset(eos_prompt);
            auto reference = engine.generate(64);
            check(engine.terminal() && !reference.empty(), "EOS fixture did not terminate");
            engine.reset(eos_prompt);
            size_t done = 0;
            while (!engine.terminal()) {
                auto count = std::min<size_t>(4, reference.size() - done);
                check(count > 0, "EOS verification made no progress");
                auto result = engine.verify(slice(reference, done, done + count), reference.size() - done);
                check(result.emitted == slice(reference, done, done + result.emitted.size()), "EOS sequence differs");
                done += result.emitted.size();
            }
            check(done == reference.size() && engine.generate(2).empty(), "Generated after EOS");
            auto ended_position = engine.position();
            auto terminal_result = engine.verify(Tokens{0}, 8);
            check(terminal_result.terminal && terminal_result.emitted.empty() && engine.position() == ended_position,
                  "Verification changed terminated session");
            passed.push_back("eos_stops_generation");

            const auto eos_token = reference.back();
            auto ordinary_prompt = engine.tokenize(prompts[0]);
            engine.reset(ordinary_prompt);
            auto ordinary_reference = engine.generate(16);
            engine.reset(ordinary_prompt);
            auto wrong_eos = slice(ordinary_reference, 0, 4);
            wrong_eos[1] = eos_token;
            auto corrected = engine.verify(wrong_eos, 16);
            check(corrected.accepted == 1 && !corrected.terminal && corrected.emitted == slice(ordinary_reference, 0, 2),
                  "Incorrect draft EOS ended generation");
            check(engine.generate(8) == slice(ordinary_reference, 2, 10), "Rejected EOS polluted KV continuation");
            passed.push_back("incorrect_draft_eos_rejected");

            Tokens full(GreedyVerifier::context_size - 2, engine.tokenize(" word").back());
            engine.reset(full);
            bool rejected = false;
            try { engine.verify(Tokens(4, 1), 8); } catch (const std::invalid_argument &) { rejected = true; }
            check(rejected && engine.position() == full.size() && engine.kv_tail() == (llama_pos)full.size() - 1,
                  "Context limit failed or changed KV state");
            passed.push_back("context_overflow_rejected");
        }
        llama_backend_free();
        std::ofstream report(argv[3]);
        check(report.good(), "Cannot create report");
        report << "{\n  \"completed\": true,\n  \"engine_commit\": \"59b716523\",\n"
                  "  \"scope\": \"local greedy block verification and real KV rollback; oracle test candidates, no speed claim\",\n"
                  "  \"passed_count\": " << passed.size() << ",\n  \"passed\": [";
        for (size_t i = 0; i < passed.size(); ++i) report << (i ? "," : "") << "\n    \"" << passed[i] << "\"";
        report << "\n  ]\n}\n";
        report.flush();
        check(report.good(), "Could not write complete report");
        std::cout << "REAL KV VERIFICATION: PASS (" << passed.size() << " scenarios)\n";
        return 0;
    } catch (const std::exception & error) {
        std::cerr << "VERIFICATION FAILED: " << error.what() << "\n";
        return 1;
    }
}
