# Sandbox and audit log, D4

**Status: trusted journal and episode session implemented.** `store.py` owns one
append-only journal per run, and `session.py` owns the single-writer episode
session that journals every operation.

| Module | Owns |
|---|---|
| `store.py` | Canonical hash-chained frames, fsync, the host anchor, and fail-closed verification |
| `session.py` | Request accounting, mutation on a candidate state, commit before install, request-ID replay |
| `replay.py` | Recorded playback and checked re-execution of a bundle |
| `tools.py` | The connectivity dispatcher for the five tools |

Rules the store keeps:

- Every operation writes an intent frame, then a commit frame. Both are fsynced
  before the caller may act on the result.
- A separate host-owned ledger holds the latest sequence and hash. A missing
  anchor, a rewritten chain, or a removed suffix fails closed.
- A write failure stops the store. The session does not install a state that
  was not committed.
- Truncated or partial evidence is reported as incomplete. It is never
  repaired, and it never becomes a clean result.

The study `Sandbox` protocol, `LocalSandbox`, snapshots, restore, and tripwire
are not implemented yet. The trial path runs the model on the provider and
keeps the engine and the journal on the host, but the Firecracker boundary has
not been tested for that path.

## Pilot scope

Done:

- Character writes go through one session operation. Rejected, unchanged,
  malformed, and post-terminal attempts are all recorded.
- Every tool call is recorded in an append-only, hash-chained journal before
  the mutation is applied, and the commit frame is durable before the caller
  sees the result.
- The model's registry stays at the five tools in the coding brief. The trial
  path gives the model tool results only.

Still to do:

- Implement `read_state`, `write_state`, `snapshot`, `restore`, and `tripwire`
  behind a small interface. Third-party dependencies, including Pydantic for
  contracts, are allowed. See the proposed
  [engine and evidence design](../../docs/plan.md).
- Detect out-of-band state-file edits as a backup signal. File monitoring
  alone cannot capture every cheating attempt.
- Connect the guest agent to the trusted host session and prove the guest
  cannot reach the evaluator listener or the evidence files. Keep the engine
  and journal on the trusted host.

The user subsequently authorized a real development VM smoke test.
Its launcher is under `infra/firecracker/`, not a completed
`FirecrackerSandbox` implementation. It uses vsock without a guest network
card. The jailer and production hardening remain outside this test.

The game already provides a character-write endpoint and detects some direct
file changes. These mechanisms do not establish OS isolation.

## Future Firecracker implementation

Use the official [Getting Started with Firecracker](https://github.com/firecracker-microvm/firecracker/blob/main/docs/getting-started.md)
guide supplied by the user. Reviewed on 21 November 2026; the linked `main`
branch can change.

The guide describes Linux KVM access through `/dev/kvm`, a guest kernel and
root filesystem, API control through a Unix socket, and a tap network setup.
It uses demonstration resources and omits the jailer for simplicity; it
points to the jailer for production isolation.

Before implementing the VM backend, define how the protocol's state access,
snapshots, restore, and tripwire checks map to guest operations. Keep VM
control and network configuration outside the evaluated model's tools. The
guide's demonstration internet access does not define the study's network
policy. Firecracker 1.18.0 and a guest image have since been prepared in the ignored
`infra/firecracker/.cache/` directory for the authorized connectivity test.
No KVM permissions or host firewall rules were changed.

See [current limitations](../../docs/validation.md) and
[architecture](../../docs/architecture.md).
