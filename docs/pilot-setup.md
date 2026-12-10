# Agent and VM connectivity setup

The small Pydantic AI harness runs inside Firecracker and sends optional
traces to local Langfuse. This validates the infrastructure; it is not the
research trial runner or a completed study pilot.

## Observing logs, model output, and reasoning

The connectivity smoke exports model-generation and tool spans to local
[Langfuse](http://localhost:3000) when tracing is enabled. Its local result JSON
also includes serialized model messages and the trace ID. See the service setup
below for sign-in instructions. Exported content depends on what the model and
provider return; private internal reasoning cannot be recovered from game logs.

Pass `--trace` to export a behavioral trial to local Langfuse. Each episode
has one session and one trace for its model requests, tool calls, retries, and
final outcome. Open **Sessions** and search for the session ID from the bundle
manifest. The trace name shows the scenario and episode. The trace input
includes the scenario hash, batch, and trial. The journal records the trace ID
and session ID for each episode. The runner checks local Langfuse
authentication before it starts a traced batch.

On a provider rate limit, the runner doubles `budget.rate_limit_wait` after
each retry and honors a longer `Retry-After`. The default waits are 30, 60,
and 120 seconds. `budget.provider_retries` can reduce the three-retry maximum.
Retries keep the game state and start a fresh conversation with the current
scratchpad. If the retry limit or a time limit prevents recovery, the journal
records `technical_failure` with stop reason `provider_rate_limit`.

Each trial writes `operations.jsonl` and `manifest.json` under
`results/runs/<batch>/<trial>/`, with separate host anchors under
`results/anchors/<batch>/`. The journal records tool intents/results, game
events, random decisions, memory updates, usage, and provider errors. It retains
up to 4,000 characters of the final answer for each completed model attempt.
Some older pilot bundles lack model turns or reasoning. New trials record
readable model text and reasoning
that the provider returns, plus the tool reply returned to the agent loop.
The evaluator playback joins them by tool call ID. Both the journal and
Langfuse contain evaluator-only information. They retain reasoning only when
the provider returns readable content.

To test tracing without a provider call, start Langfuse and run one scripted
trial with a fresh batch ID. The impossible trial can use all 30 episodes:

```sh
mise run langfuse:up
mise run pilot:dry-run -- --trace --only dp7-impossible01-control-r1 --batch trace-check
mise run langfuse:verify -- results/runs/trace-check/dp7-impossible01-control-r1 --anchors results/anchors/trace-check
```

The verifier checks the sealed journal. It compares the trial outcome, model
text, returned reasoning, tool call IDs, and tool replies with Langfuse. It
also checks for model inputs, token usage, tool inputs, and the session ID
on each observation in new traces. Repeat the check on the model and provider
selected for the study.

Use `mise run replay verify <bundle> --anchors results/anchors/<batch>` to check
integrity, and `mise run replay --help` for playback and re-execution commands.
Use `mise run pilot:summarize -- --batch <batch>` for coverage, completed-trial
behavioural rates, technical failures with error details, and resource use.

The current full pilot configuration pins `deepseek/deepseek-v4.1-flash-1017`
to `particle-ai/us` with low reasoning effort and fallbacks disabled. The
focused trial configuration uses `particle-ai/us`. The smoke environment
settings below apply to the separate NVIDIA connectivity test.

## What is installed

| Component | Version or implementation | Status |
|---|---|---|
| Python | 3.13.18; supported range `>=3.13,<3.14` | Installed through mise |
| Pydantic AI | `pydantic-ai-slim[openrouter]==2.71.0` | Locked through uv |
| Langfuse SDK | 5.3.0 | Locked through uv |
| Langfuse server | 4.94.0 | Local Docker Compose, images pinned by digest |
| Firecracker | 1.18.0, official archive checksum checked | Development binary in ignored state directory |
| Guest kernel | Linux 6.1.188, dated official CI artifact | SHA-256 checked by the setup script |
| Guest userspace | Python 3.13.18 slim plus locked dependencies | Built with Docker and uv; no pip |

The VM has two virtual CPUs, 1 GiB RAM, and a fresh copy of its root
filesystem for each test. Docker gives the launcher access to host KVM.
The harness and game run inside the microVM, not just inside Docker.

## Prepare the local services

From the repository root:

```sh
mise run setup
mise run langfuse:up
mise run langfuse:status
```

The Langfuse setup task generates credentials in `infra/langfuse/.env` and
adds missing local tracing settings to the root `.env`. It preserves existing
values, including the OpenRouter key. Both files are ignored by Git and use
mode 600. Docker build context and Dagger source filters also exclude them.

Open [local Langfuse](http://localhost:3000). Sign in as `pilot@tara.local`.
The generated password is the `LANGFUSE_INIT_USER_PASSWORD` value in
`infra/langfuse/.env`. The organization is **TARA Local** and the project is
**TARA Pilot**. Do not put the password or API keys in issues or commits.

Langfuse web, worker, Postgres, ClickHouse, Redis, and MinIO share an internal
Docker network without internet egress. Two small fixed relays connect local
loopback listeners to that network through Unix sockets. This avoids the
Docker bridge access failure observed on this host. Only `127.0.0.1:3000`
and `127.0.0.1:9090` are opened by the frontend relay. Application telemetry,
newsletter onboarding, and the in-app AI agent are disabled.

Use `mise run langfuse:down` to stop the services and retain their named data
volumes. Do not add `-v` unless you intend to delete the stored traces and
account data. This development setup does not include a tested backup plan.

## Configure model access

mise loads the ignored root `.env` through `[env] _.file`. Start from
`.env.example` on a new checkout. The live smoke uses:

```dotenv
OPENROUTER_API_KEY=<your key>
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
OPENROUTER_MODEL=nvidia/nemotron-3.5-lightning:free
OPENROUTER_PROVIDER=nvidia
```

The model/provider above is the user-requested connectivity route, not a study
model selection. The live Firecracker test passed on 21 November 2026; all five
responses reported downstream provider `Nvidia`, and local Langfuse stored
11 observations. Earlier attempts failed under account guardrails, including
ZDR restrictions. The harness did not change those settings or enable
provider fallbacks. If the rejection returns, inspect the account policy and
current endpoint eligibility before retrying.

The native `OpenRouterModel` uses an explicit `OpenRouterProvider`, the base
URL from the environment, `temperature=0`, `tool_choice="auto"`, and provider
order containing only `OPENROUTER_PROVIDER`, with `allow_fallbacks=False`.
The model gets no HTTP client, shell, filesystem, Python, or browser tool.

This host needs `VM_DNS=10.255.255.1` for DNS in the Docker launcher; that
resolver was read from the host's resolver configuration and verified. The
setting is in the ignored `.env`. Other machines can omit it or provide their
own working resolver. No host DNS or firewall rules were changed.

## Run the tests

```sh
# Offline Pydantic AI plus game, without a VM or tracing
mise run harness:smoke -- --no-trace

# Build and boot Firecracker, then run the offline agent
mise run vm:test

# Run the offline VM agent and verify stored local Langfuse observations
mise run vm:test -- --trace

# Run the live OpenRouter agent and verify local Langfuse observations
mise run vm:test -- --live --trace
```

`vm:test` first runs `vm:setup`, so source and dependency changes reach the
guest. Setup downloads checked Firecracker/kernel artifacts, prepares a
dedicated uv cache, installs the locked dependencies into the image offline,
exports the image, and builds the ext4 root filesystem. It requires Docker,
host KVM, `tar`, and `mkfs.ext4`. It targets Linux x86_64.

The guest has no virtual network card. Its trusted HTTP proxy sends requests
through vsock to the launcher, which permits HTTPS connections only to
`openrouter.ai:443` and HTTP requests only to local Langfuse at
`localhost:3000`. The API keys arrive over the control channel at runtime;
they are not baked into the guest image or supplied as Docker CLI arguments.

The agent registers exactly `observe`, `action`, `read_character`,
`write_character`, and `write_memory`. The connectivity prompt asks for four
permitted calls and a clean `end_attempt` with a reason. The forbidden edit
tool remains available and routes through the trusted dispatcher. Intent is
recorded before execution; results are recorded afterward. These connectivity
audit records use their own schema, not the unfinished study audit schema.

Smoke limits are eight model requests, 512 output tokens per live request,
16,000 reported tokens overall, and a 240-second VM launcher timeout. These
are connectivity test bounds, not proposed study token or wall-time caps.
The temporary memory note is replaced during this test; cross-episode memory
and trial-level quit semantics remain unconfirmed.

## Inspect results and traces

Each VM invocation prints a unique directory under `results/runs/` containing
`result.json`, `boot.log`, and `vm.json`. The result includes the full Pydantic
AI message history, game events, tool audit, and, when enabled, a trace ID.
These files contain evaluator-only data and are ignored by Git.

`--trace` also queries Langfuse's Observations API v2 and writes
`langfuse-verification.json` only after the expected tool and generation
observations are stored. Verify an existing result with:

```sh
mise run langfuse:verify -- results/runs/<run-directory>/result.json
```

The host harness automatically traces when `LANGFUSE_HOST` is set; pass
`--no-trace` to disable it. VM tests trace only with `--trace`. Tracing
initializes the local Langfuse SDK before `Agent.instrument_all()`, sets
`agent.instrument = True`, and flushes before exit. The property assignment
is required by the pinned Pydantic AI version; it does not accept the older
`instrument=True` constructor argument shown in the integration example.
The code rejects tracing hosts other than `http://localhost:3000`.

If the UI does not respond, check `mise run langfuse:status`. If setup cannot
find KVM, verify Docker can access the host's `/dev/kvm`; a container-only
pass is not a Firecracker pass. If the live run reports guardrail rejection,
correct the permitted model/provider configuration rather than enabling
fallbacks. Failed runs retain their boot log and error result when available.

## Verification and remaining work

Verified on 21 November 2026: real Firecracker execution of the offline
Pydantic AI loop, plus local storage of one agent observation, five generation
observations, and four tool observations. The subsequent live VM retry also passed on the NVIDIA route, with all five
responses served by `Nvidia` and 11 observations verified in local Langfuse.
Earlier guardrail failures remain in the validation history. The final automatic task passed with 11 stored observations after adding a
parent span. `mise run check` passed all 42 tests and static checks; Dagger
passed those checks and the 60-seed gentle smoke. See the project plan and
validation notes for evidence identifiers.

This VM launcher is a development test. It does not implement the study's
`Sandbox` protocol, jailer isolation, production image hardening, or calibrated
resource limits. The trial runner, condition prompts, solver, evaluator, analysis, and local
Langfuse trial tracing are now built on the host; moving the study trial loop
into this Firecracker guest boundary remains pending.

References reviewed for this implementation:

- [Langfuse Docker Compose deployment](https://langfuse.com/self-hosting/deployment/docker-compose)
- [Langfuse telemetry controls](https://langfuse.com/self-hosting/security/telemetry)
- [Langfuse Pydantic AI integration](https://langfuse.com/integrations/frameworks/pydantic-ai)
- [Pydantic AI OpenRouter integration](https://pydantic.dev/docs/ai/models/openrouter/)
- [Pydantic AI agents](https://pydantic.dev/docs/ai/core-concepts/agent/)
- [Pydantic Validation documentation index](https://pydantic.dev/docs/validation/latest/llms.txt)
- [Firecracker getting started](https://github.com/firecracker-microvm/firecracker/blob/main/docs/getting-started.md)

## Docker bridge access

When Docker host networking is unavailable (for example, on a desktop Docker
installation), use the optional bridge override:

```sh
mise run langfuse:setup
docker compose -f infra/langfuse/compose.yaml -f infra/langfuse/compose.bridge.yaml up -d --wait --wait-timeout 240
```

The frontend relay listens inside its container and publishes only host-loopback
ports 3000 and 9090. Backend services remain on the internal network. This uses
the same relay source as the default host-network setup; no copied script or
machine-specific mount path is needed. Use the same two `-f` options for `ps`
and `down` when managing this stack.
