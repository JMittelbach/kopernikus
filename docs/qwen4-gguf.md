# Kopernikus Qwen4 35B-A3B Mixed-Q3 v1

This optional text profile runs one coding request locally, prints the answer and stops its server.
It leaves the MLX model, the web UI and the interactive agent unchanged.
It has no access to tools, working files or chat history. Review generated code before running it.

## Model files

Download [the public v1 bundle](https://huggingface.co/JannesMitt/Kopernikus-Qwen4-35B-A3B-Mixed-Q3-GGUF/tree/ca8eb07e265a95c243b8753f8c44f7b14b20b790)
with the Hugging Face CLI. Skip this step if the four files are already installed.

```sh
hf download JannesMitt/Kopernikus-Qwen4-35B-A3B-Mixed-Q3-GGUF \
  --revision ca8eb07e265a95c243b8753f8c44f7b14b20b790 \
  --local-dir "${KOPERNIKUS_HOME:-$HOME/.kopernikus}/models/qwen4-mixed-q3"
```

Use the names and SHA-256 digests in the [pinned manifest](../kopernikus/qwen4-gguf.json).
Keep both GGUF shards, `code.gguf` and `web.gguf` together in
`~/.kopernikus/models/qwen4-mixed-q3/` (26.715 GiB in total).
With a custom `KOPERNIKUS_HOME`, use its `models/qwen4-mixed-q3/` directory.
Pass `--model-dir /path/to/bundle` to use another location.
The regular `kop pull qwen4` command fetches a different MLX model.

## Run on Apple silicon

Use a trusted `llama-server` build with Qwen4 tokenizer support, Metal, lazy loading,
draft MTP and per-request LoRA scales. The test used the server from Ollama 0.40.26
on Apple silicon. The 0.40.19 build failed to load the tokenizer.
The binary is separate from the model. Pass its path with `--server` or put
`llama-server` on your PATH.

```sh
kop qwen4-gguf --verify
kop qwen4-gguf --server /path/to/llama-server --ask 'Write a Rust function to group adjacent duplicates.'
kop qwen4-gguf --server /path/to/llama-server --ask 'SQL: SELECT title __MISSING__ books'
```

Verification reads all four files without starting inference. Each request also verifies them before startup.
The server uses a temporary API key and a loopback port, 8,192 tokens of context,
one slot and no prompt cache. Ordinary replies are limited to 1,024 tokens.
The command neither downloads a model nor starts a background service.

## Profile

The base is [Huihui's Qwen4-35B-A3B abliterated GGUF](https://huggingface.co/huihui-ai/Huihui-Qwen4-35B-A3B-abliterated-GGUF/tree/cd4a6a66a2fa23be677e1fca1a415361aa894ecb).
The upstream model has reduced refusal behavior. Qwen4 names the model generation.
Starting with UD-Q4_K_M, we requantized 123 expert matrices to Q3_K and kept the
remaining tensor formats. The second shard is byte-for-byte identical to its source.

| Request | Code scale | Web scale |
| --- | ---: | ---: |
| Ordinary text | 0.25 | 0 |
| Code containing `__MISSING__` | 1 | 0 |
| Short single-identifier gap with a supported prefix | 0 | 1 |

A single gap at most 1,200 characters long starting with `HTML:`, `CSS:`,
`JavaScript:` or `SQL:` uses a grammar for one name or keyword and a 12-token limit.

## Local measurement

On one M5 Pro Mac with 48 GiB of unified memory, the model with adapters reached
36.34 tokens/s median on three coding prompts at 8,192 context. Peak observed RSS
was 17.75 GiB and swap usage did not increase. RSS is not a full measure of unified memory.
The profile passed 11 of 16 Python function checks versus 9 of 16 with the same base
alone. These are small development checks using a benchmark harness. The throughput
excludes file verification and model startup.
