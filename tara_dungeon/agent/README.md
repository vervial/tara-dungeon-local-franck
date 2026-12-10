# Agent framework, D2

**Status: connectivity harness implemented; study trial runner lives in `tara_dungeon/trial/`.**
`smoke.py` builds a Pydantic AI agent with exactly the five game tools, a
scripted offline model or the native OpenRouter model/provider, and optional
local Langfuse instrumentation. It calls the trusted dispatcher; the agent
functions do not write character files directly.

Run `mise run harness:smoke -- --no-trace` for the offline host test. Run
`mise run vm:test -- --trace` for Firecracker plus local tracing. See
[setup and verification](../../docs/pilot-setup.md) for credentials, live
routing, limits, evidence, and remaining work.

The connectivity prompt asks the model to inspect the game and end the
smoke episode. It is not either study condition and must not be used for
research outcome measurement. Temporary smoke memory is for connectivity checks only; the study trial
runner implements carried per-trial notes.
