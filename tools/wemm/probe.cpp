// The original CLI is still the entry point for all inference and preparation.
#include "ggml.h"
#include "ggml-alloc.h"
#include "ggml-backend.h"
#include "nlohmann/json.hpp"
#include <array>
#include <cstring>
#include <iostream>

int wemm_main(int argc, char **argv);

// Run a small graph without a scheduler so it cannot silently fall back to CPU.
static bool test_gpu(ggml_backend_t backend) {
    auto *ctx = ggml_init({2 * 1024 * 1024, nullptr, true});
    if (!ctx) return false;
    std::array<float, 256> values{};
    values.fill(3.0f);
    auto *input = ggml_new_tensor_1d(ctx, GGML_TYPE_F32, values.size());
    auto *output = ggml_add(ctx, input, input);
    auto *graph = ggml_new_graph(ctx);
    ggml_build_forward_expand(graph, output);
    auto *buffer = ggml_backend_alloc_ctx_tensors(ctx, backend);
    bool ok = false;
    if (buffer) {
        ggml_backend_tensor_set(input, values.data(), 0, sizeof(values));
        if (ggml_backend_graph_compute(backend, graph) == GGML_STATUS_SUCCESS) {
            ggml_backend_synchronize(backend);
            ggml_backend_tensor_get(output, values.data(), 0, sizeof(values));
            ok = true;
            for (float value : values) ok = ok && value == 6.0f;
        }
        ggml_backend_buffer_free(buffer);
    }
    ggml_free(ctx);
    return ok;
}

int main(int argc, char **argv) {
    if (argc != 2 || std::strcmp(argv[1], "--videonote-probe") != 0)
        return wemm_main(argc, argv);
    ggml_backend_load_all();
    // Tencent's audio encoder also selects the first GPU, not a BLAS accelerator.
    auto *gpu = ggml_backend_init_by_type(GGML_BACKEND_DEVICE_TYPE_GPU, nullptr);
    nlohmann::json result = {{"gpu", false}};
    if (gpu) {
        auto device = ggml_backend_get_device(gpu);
        result["backend"] = ggml_backend_reg_name(ggml_backend_dev_backend_reg(device));
        result["device"] = ggml_backend_dev_description(device);
        result["gpu"] = test_gpu(gpu);
        ggml_backend_free(gpu);
    }
    std::cout << result.dump() << std::endl;
    return 0;
}
