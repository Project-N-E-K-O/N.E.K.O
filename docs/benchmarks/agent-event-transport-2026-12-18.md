# Merged event transport measurements, 2026-12-18

> Historical baseline. See the [next measurement](./merged-service-transport-2026-12-19.md) for the updated defaults, full turn checks and Memory workloads.

These measurements led to keeping ZeroMQ as the default on December 18. The opt-in path saved about 0.35–0.38 ms at the median in a Windows microbenchmark. Large requests had worse tail latency in both runs. These measurements do not establish a user-visible improvement to voice or task completion time.

## Reproduction

Check out [revision `ee4027ae3f`](https://github.com/Project-N-E-K-O/N.E.K.O/tree/ee4027ae3fb228fd86f272af46546f501fdb1455) and run the command below from the root of that checkout. At that revision, the direct transport encoded and decoded the entire event as JSON. The [December 19 implementation](./merged-service-transport-2026-12-19.md) uses a scalar snapshot for this payload.

```powershell
uv run python -m scripts.benchmark_agent_event_transport --pairs 8 --samples 500
```

The benchmark alternates the order of the two modes for each pair. It uses the production bridges, synthetic ASCII text, ephemeral loopback ports and a launcher binding with simulated service task sets. An Agent handler immediately acknowledges each request. Each measurement starts before `publish_turn_check_reliably` constructs the event and ends when Main resolves the ACK waiter. There are no model calls or real user events. Each payload size has 20 unmeasured warmups per mode and pair. The benchmark aborts on a missed ACK.

## Results

Windows, Python 3.11.18, pyzmq 27.3.0. Each row contains 4,000 measured round trips. Times are in microseconds. The machine was also running development workloads.

| User text bytes | Transport | Median | P95 |
|---:|---|---:|---:|
| 512 | ZeroMQ | 414.20 | 552.00 |
| 512 | In process | 67.60 | 304.10 |
| 8,192 | ZeroMQ | 438.60 | 588.60 |
| 8,192 | In process | 70.60 | 314.30 |
| 65,536 | ZeroMQ | 542.05 | 721.60 |
| 65,536 | In process | 163.50 | 1,262.20 |

A shorter run of four pairs and 300 samples per pair also showed the 65,536-byte P95 increase, from 828.90 to 1,001.00 µs. The transport retains the JSON snapshot so a receiver never observes mutations made after a send. In direct mode, decoding the snapshot runs on the shared event loop. More profiling would be needed to attribute the increase to any specific operation.

## Scope

At the measured revision, `NEKO_AGENT_EVENT_TRANSPORT=inprocess` enabled direct delivery in the merged launcher. Setting `zmq` or leaving the variable unset selected ZeroMQ. Standalone servers always used ZeroMQ. Mode selection was shared for the life of the merged run.

Only Main → Agent reliable requests and Agent → Main replies used local delivery. Session broadcasts and frame copies used PUB/SUB. The plugin service continued sending through Main's PULL socket. The benchmark excludes those independent lanes, connection setup, model latency, memory usage and concurrent request bursts.

A local send succeeds when the target service admits the event into its task set. Normal Uvicorn shutdown drains accepted work. Its existing grace timeout and forced cancellation still apply. An ACK remains a separate application-level signal.
