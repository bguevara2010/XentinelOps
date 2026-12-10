# Phase 00 local setup

Run `make bootstrap` from the repository root. The bootstrap prepares the Python virtual environment and reports which optional tools it can find. It uses executables already installed locally. To use the same project tools in your current shell, run these commands from the repository root.

```bash
export PATH="$PWD/.tools/bin:$PWD/.tools/ollama/bin:$PATH"
source .venv/bin/activate
```

## Tool versions observed on the development host

| Tool | Version |
| --- | --- |
| Bash | 5.2.21 |
| GNU Make | 4.3 |
| Git | 2.43.0 |
| Python | 3.12.3 |
| Docker CLI | 29.1.3 |
| Docker Compose | 2.40.3+ds1-0ubuntu1~24.04.1 |
| Podman CLI | 4.9.3 |
| kind | 0.31.0 |
| kubectl client | 1.35.12 |
| Helm | 3.20.2 |
| Terraform | 1.14.0 |
| AWS CLI | 2.43.6 |
| Ollama client | 0.40.21 |

These are observed versions. The bootstrap does not pin them. The table records CLI versions. The Docker daemon result is documented below. Runtime access for Podman, Kubernetes, and AWS remains unverified.

## Ollama CPU smoke test

On 2026-12-09, Ollama 0.40.21 served the cached `qwen2.5:1.5b` model from `.tools/ollama-models` on loopback. The generation endpoint returned `READY` with `done: true`, `done_reason: "stop"`, and two evaluated tokens in about 7.89 seconds. The model ID was `65ec06548149`, and `ollama ps` reported `100% CPU` with the `llamacpp` runner.

To repeat the test with the same cache, export these variables in the shell that starts the server. Run the client commands from another shell with the same `OLLAMA_HOST` and the project tools on your `PATH`.

```bash
export OLLAMA_MODELS="$PWD/.tools/ollama-models"
export OLLAMA_HOST=127.0.0.1:11435
CUDA_VISIBLE_DEVICES=-1 ROCR_VISIBLE_DEVICES=-1 ollama serve
```

```bash
export OLLAMA_HOST=127.0.0.1:11435
curl --fail --silent --show-error -H 'Content-Type: application/json' \
  -d '{"model":"qwen2.5:1.5b","prompt":"Reply with the single word READY.","stream":false,"options":{"num_gpu":0,"temperature":0,"num_predict":16}}' \
  "http://$OLLAMA_HOST/api/generate"
ollama ps
```

## Docker and Compose

Docker CLI 29.1.3 and Docker Compose `2.40.3+ds1-0ubuntu1~24.04.1` returned their versions. The Compose plugin successfully parsed the sample configuration below.

```bash
printf 'services:\n  smoke:\n    image: hello-world\n' | docker compose -f - config --quiet
```

## Closeout verification

On 2026-12-09, the following commands passed as `bguevara` (UID 1000).

| Command | Observed result |
| --- | --- |
| `git fetch origin` | Fetch succeeded. Local `main` and the refreshed `origin/main` both pointed to `927ad9d`. |
| `docker info` | Connected to the Docker daemon and reported server version 29.1.3. |
| `docker ps` | Listed running containers successfully. The list was empty. |
| `docker compose version` | Reported `2.40.3+ds1-0ubuntu1~24.04.1`. |
| `make check` | Passed the Bash syntax check and bootstrap tool inventory. |

The initial shell lacked the active `docker` group and received a permission error from `/var/run/docker.sock`. The Docker checks passed in a subprocess started with `sg docker`, using the existing group membership for `bguevara`.

## Review before publishing

```bash
git status --short --branch
git diff --check
git status --short --untracked-files=all
```

Review the bootstrap, documentation, and ignore rules before staging. Tool binaries, the virtual environment, local credentials, and Terraform state belong outside the commit.
