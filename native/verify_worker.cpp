#include "greedy_verifier.h"
#include "ggml-backend.h"
#include <iostream>
#include <sstream>
#include <stdexcept>

using Tokens = std::vector<llama_token>;

static int number(std::istringstream & in, int minimum, int maximum) {
    int value;
    if (!(in >> value) || value < minimum || value > maximum) throw std::invalid_argument("number");
    return value;
}
static void end(std::istringstream & in) {
    std::string extra;
    if (in >> extra) throw std::invalid_argument("trailing input");
}
static Tokens tokens(std::istringstream & in, int maximum, int vocab_size) {
    Tokens result(number(in, 1, maximum));
    for (auto & t : result) t = number(in, 0, vocab_size - 1);
    end(in);
    return result;
}
static void array(const Tokens & values) {
    std::cout << '[';
    for (size_t i = 0; i < values.size(); ++i) std::cout << (i ? "," : "") << values[i];
    std::cout << ']';
}
static std::string unhex(const std::string & input) {
    if (input.empty() || input.size() % 2 || input.size() > 32768) throw std::invalid_argument("hex size");
    auto digit = [](char c) {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        throw std::invalid_argument("hex digit");
    };
    std::string result;
    for (size_t i = 0; i < input.size(); i += 2) result += char(digit(input[i]) * 16 + digit(input[i + 1]));
    return result;
}

// Private pipe protocol. Only the Python parent owns this worker; no network listener.
int main(int argc, char ** argv) {
    if (argc != 3) return 2;
    try {
        ggml_backend_load_all_from_path(argv[1]);
        llama_backend_init();
        {
            lemonmesh::GreedyVerifier engine(argv[2]);
            std::cout << "{\"ok\":true,\"ready\":true,\"engine_commit\":\"59b716523\",\"vocab_size\":"
                      << engine.vocab_size() << "}" << std::endl;
            std::string line;
            while (std::getline(std::cin, line)) {
                try {
                    if (line.size() > 33000) throw std::invalid_argument("line size");
                    std::istringstream in(line);
                    std::string command;
                    in >> command;
                    if (command == "QUIT") { end(in); break; }
                    if (command == "TOKENIZE") {
                        std::string hex;
                        in >> hex;
                        end(in);
                        const auto result = engine.tokenize(unhex(hex));
                        std::cout << "{\"ok\":true,\"tokens\":";
                        array(result);
                    } else if (command == "RESET") {
                        engine.reset(tokens(in, 511, engine.vocab_size()));
                        std::cout << "{\"ok\":true";
                    } else if (command == "SYNC") {
                        engine.synchronize(tokens(in, 511, engine.vocab_size()));
                        std::cout << "{\"ok\":true";
                    } else if (command == "CLEAR") {
                        end(in);
                        engine.clear();
                        std::cout << "{\"ok\":true";
                    } else if (command == "VERIFY") {
                        int budget = number(in, 0, 128);
                        auto result = engine.verify(tokens(in, 8, engine.vocab_size()), budget);
                        std::cout << "{\"ok\":true,\"accepted\":" << result.accepted << ",\"emitted\":";
                        array(result.emitted);
                    } else if (command == "GENERATE") {
                        // Local reference/draft generation; deliberately absent from the HTTP API.
                        int count = number(in, 0, 128);
                        end(in);
                        const auto result = engine.generate(count);
                        std::cout << "{\"ok\":true,\"tokens\":";
                        array(result);
                    } else if (command == "STATE") {
                        end(in);
                        std::cout << "{\"ok\":true";
                    } else throw std::invalid_argument("unknown command");
                    std::cout << ",\"position\":" << engine.position() << ",\"kv_tail\":" << engine.kv_tail()
                              << ",\"terminal\":" << (engine.terminal() ? "true" : "false")
                              << ",\"decode_calls\":" << engine.decode_calls()
                              << ",\"decoded_tokens\":" << engine.decoded_tokens() << "}" << std::endl;
                } catch (const std::invalid_argument &) {
                    std::cout << "{\"ok\":false,\"error\":\"invalid_request\",\"fatal\":false}" << std::endl;
                } catch (const std::exception & e) {
                    std::cerr << "Worker failure: " << e.what() << '\n';
                    std::cout << "{\"ok\":false,\"error\":\"native_failure\",\"fatal\":true}" << std::endl;
                }
            }
        }
        llama_backend_free();
        return 0;
    } catch (const std::exception & e) {
        std::cerr << "Worker startup failure: " << e.what() << '\n';
        return 1;
    }
}
