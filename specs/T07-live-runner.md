# T07 Live runner
Status: approved
Brief: Run T03 polling and T05/T08 detectors as part of the normal T11 API application lifecycle; persist generated events and dispatch only newly persisted events through T11 webhooks.

## Goal
Provide a long-running live service that polls the configured monitored airfields, keeps an honest rolling view of recent ADS-B data, runs airport disruption and watchlist detectors, writes evidence/events through existing stores, and dispatches persisted new events. A missing baseline or unavailable feed is visible as missing coverage and never converted to zeros or synthetic live detections.

## Files
- create: `src/seclayer/live_runner.py`
- modify: `src/seclayer/store.py` add `EventStore.append_new(events) -> list[Event]`, returning exactly the events newly committed while holding the writer lock; retain `append(events) -> int` unchanged for all existing callers.
- create: `tests/test_live_runner.py`
- modify: `src/seclayer/ingest/poller.py` (minimal public flush outcome: expose whether the most recent flush succeeded and pending buffered row count; retain the current retry behavior)
- modify: none of T05, T08, T09, T11 implementation files; consume their public interfaces.

## Interfaces
```python
@dataclass(frozen=True)
class LiveRunnerConfig:
    airfields: tuple[str, ...] = tuple(MONITORED)
    radius_nm: float = 40.0
    lookback: timedelta = timedelta(hours=6)
    interval_s: float | None = None  # None uses IngestSettings.interval_s

class LiveRunner:
    def __init__(self, settings: Settings, ingest_settings: IngestSettings,
                 config: LiveRunnerConfig, *, providers=None, clock=None) -> None: ...
    def start(self, app: FastAPI) -> None: ...
    def close(self) -> None: ...

def live_runner_extension(runner: LiveRunner) -> Extension: ...
```
`providers` and `clock` are injectable T03 `ReadsbProvider` and `Clock` implementations for tests and controlled mock runs. The app extension registers one T11 `lifespan_hook`; it starts the polling/detection worker on entry and signals/joins it on exit. It uses `app.state.event_store`, `evidence_store`, and `dispatcher` rather than constructing competing stores or dispatchers.

## Behaviour
1. Validate all configured ICAOs against `MONITORED`; default to all monitored airfields, once each, using T03 `build_points`. Invalid/empty configuration fails startup clearly. Use T03 `build_providers`, `LivePoller`, `normalize_aircraft`, `write_states_atomic`, and its status file; keep its provider fallback, throttling, dedupe, and interruptible wait behavior.
2. Each cycle polls all configured points, flushing successful normalized rows to the T03 hourly Parquet state partitions, then scans `[now-lookback, now)` via `scan_states`. Restrict detector processing to configured airfields. For each point, record the real request start and successful response time; form coverage intervals only between consecutive successful polls when no intervening poll failed and the gap is at most `2 * interval_s`. A failed/cooldown poll breaks the chain; an isolated successful response (including 0 aircraft) creates no interval. These intervals describe only observed polling continuity, not complete aircraft coverage in the queried radius. Pass only those bounded intervals, clipped to the rolling window, to T05 `run_window`; never claim all monitored airfields or the whole radius is covered because a point is configured. On restart, do not infer current coverage from old Parquet rows; coverage begins with consecutive successful polls in this process. T04's `complete` and control rules remain authoritative.
3. A flush can fail while T03 retains rows and returns no written paths. Add public `last_flush_ok` and `pending_rows` outcomes with these semantics on every `flush()` call: set `last_flush_ok=False` before work; after the state write, set it true for either a successful write or a no-op with no buffered state rows, and false if writing failed; set `pending_rows` to the current retained buffer size after the attempt. A status-file write failure is logged separately and does not change the state-write outcome. If the current state flush failed or pending rows remain, do not feed that cycle to detectors because current input is not durably visible to the scan. Retry retained rows next cycle; after successful flush scan and detect. Never infer flush success from a successful poll or an empty paths list.
4. Run T05 `run_window(states, now, store=app.state.event_store, data_dir=settings.data_dir, airfields=config.airfields, data_intervals=coverage_by_airfield, evidence=app.state.evidence_store, persist=True, run_id=stable_process_run_id)`. T05 owns hourly feature/baseline persistence, candidate confidence, continuation guard, event construction and append. Preserve its `skipped` reason per field (especially `no_baseline`) in logs/status; missing baseline means no airport-disruption event for that field, never a fabricated expected count or zero baseline.
5. Run T08 `run_detection` on the same rolling normalized states and the real watchlist loaded from `data_dir/watchlist.parquet` plus its metadata sidecar. The loader/build interface is `load_watchlist`/`load_watchlist_meta`; if the built watchlist is absent or invalid, log a clear unavailable state and skip this detector, do not run T08's synthetic replay. T08 handles its own continuation guard, evidence and store append. Since T03 queries geographic points rather than T08's hex endpoint, watchlist live coverage is limited to aircraft returned by configured point/radius requests and the matchable watchlist subset; do not claim complete watchlist coverage. Synthetic replay is permitted only through its explicit, visibly labelled replay command or an injected test fixture, never as live runner input/status.
6. Exact dispatch requires no race-prone comparison of report candidates with a later store query. Introduce a narrow runner adapter around the shared `EventStore`: delegate `query`; implement legacy `append(events) -> int` by calling `append_new(events)`, save its returned committed list for the current detector invocation, and return its length. Invoke each detector sequentially through this adapter, then dispatch only the adapter's exact newly committed events. Clear the captured list before each call. A store failure raises/returns no committed list, so dispatch nothing. `append_new` runs under the existing event writer lock, filters IDs already stored, writes only newly committed events, and returns precisely that subset. T11 dispatcher provides filtering, signing, retries and delivery log.
7. T03's `last_ingest_at` remains the source for `/v1/health`; successful parsed responses are not equivalent to complete area coverage, so expose per-field poll outcome in logs and keep T05 coverage evidence. No REST or Event schema changes.
8. Provide a dedicated `python -m seclayer.live_runner` entry point. It builds the normal T11 app with `create_app(..., extensions=(mount_mcp, live_runner_extension(...)))` when the MCP extension is available, then runs the configured ASGI server. Do not modify T11's regular REST CLI or its launch behavior. Shutdown is orderly: stop scheduling polls, let an in-flight point fetch finish, perform the same checked state flush, and make the final detection decision only if `last_flush_ok` is true and `pending_rows == 0`; then join the worker and return from the lifespan hook. T11 exits hooks before closing dispatcher, so dispatch ceases before hook exit. T03 client and runner thread close exactly once. Log and surface timeout rather than claiming clean shutdown.

## Data examples
At 12:00Z, EKCH and LKPR have successful point polls while ENGM fails. The runner scans stored live rows, passes coverage intervals only for successful point cycles, and T05 evaluates EKCH/LKPR according to T04 completeness and controls. ENGM receives a coverage/no-baseline diagnostic and no disruption event. If T05 appends one EKCH event, that event is dispatched; a T08 event is dispatched only when real watchlist rows match real feed rows.

## Errors and edge cases
- Poll failure/cooldown for one point does not mark other airfields uncovered and does not create zeros. Successful empty responses count as successful polls, not proof of full point-area coverage.
- Failed flush or remaining buffered rows suppresses detector inputs until states are durably visible to `scan_states`; retained rows are retried, never dropped for detection.
- Empty rolling state frame still executes bookkeeping but emits no fabricated detections.
- Missing/corrupt baseline cache is reported as `no_baseline` by T05; continue watchlist detection independently.
- Missing watchlist skips T08 only; report the precise path/error.
- Provider errors are handled by T03 fallback; detector/store/evidence exceptions are logged per cycle and do not cause unhandled thread termination. Do not dispatch an event if append failed.
- A slower cycle than `interval_s` runs back-to-back per T03 semantics; do not overlap detection cycles.
- Shutdown during polling always flushes available T03 rows; dispatcher drains according to existing T11 close semantics.

## Tests
- `test_default_airfields_cover_each_monitored_point_once`: config maps monitored fields to unique T03 points.
- `test_success_and_failure_produce_per_airfield_coverage`: fake providers report distinct outcomes; only successful point intervals reach T05.
- `test_successful_empty_response_is_not_claimed_as_complete_coverage`: empty successful response counts as a poll without claiming complete radius coverage.
- `test_flush_failure_retains_data_and_suppresses_detector_cycle`: writer failure leaves pending rows and no detection/dispatch until a later successful flush.
- `test_flush_status_distinguishes_noop_write_failure_and_status_failure`: no-op and successful state writes are ok, failed state writes retain pending rows, and a separate status write failure does not misreport state durability.
- `test_rolling_scan_uses_lookback_and_excludes_future`: injected clock and fixture states produce the exact half-open window.
- `test_missing_baseline_skips_only_disruption_detector`: fake T05 no-baseline report produces no event while watchlist path still runs.
- `test_missing_watchlist_does_not_run_synthetic_replay`: no watchlist results in explicit unavailable status and no synthetic event.
- `test_only_appended_detector_events_are_dispatched`: candidates/suppressed/failed append are not dispatched; appended events are dispatched once.
- `test_append_new_returns_only_events_committed_under_lock`: first insert returns the event, repeated ID returns empty, and legacy `append` still returns an integer.
- `test_coverage_uses_success_timestamps_and_breaks_on_failure_or_long_gap`: intervals use actual per-point request/response timestamps, do not bridge failed polls, and reject gaps over two cycles.
- `test_extension_shutdown_stops_worker_before_dispatcher`: lifespan exit signals and joins runner before T11 dispatcher close.
- `test_mock_provider_and_fake_clock_run_without_network`: full one-cycle integration uses injected provider/clock and writes normal state/event/evidence paths.

## Out of scope
- Changing T01 event/REST/webhook contracts, detector algorithms or T03 provider behavior beyond the flush outcome needed to make persistence status observable.
- Creating a new live API provider or live synthetic aircraft feed.
- Backfill/recovery of runner coverage intervals across restarts; no inference of historical coverage from position rows.
- Persisting events that fail store append or implementing a second webhook queue.

## Review
APPROVE

Reviewer: independent review, round 2, 28 Nov 2026. Rechecked the revised spec against T03 `LivePoller`/`PointReport`, the T05/T08 append seams, `EventStore`, T11 lifespan hooks, and the T11 CLI. The new runner-owned extension and `python -m seclayer.live_runner` entry point keep `api/__main__.py` untouched while composing MCP and live-runner extensions. The EventStore adapter's `append_new` contract plus per-detector capture/clear gives dispatch the exact successfully committed subset without dispatching duplicates; the tests cover existing IDs and failed/suppressed candidates. Flush outcomes now distinguish no-op, successful state write, failed state write, and independent status-write failure; retained rows suppress detection until successfully flushed, including shutdown.

Coverage gaps are conservatively constrained to consecutive successful polls, broken on failure/cooldown and gaps over two intervals, clipped to lookback, and not inferred across restarts. One implementation detail remains implicit: for a pair of successful polls, explicitly define the emitted interval endpoints (for example, previous poll's successful response time through the next poll's request start time) so the interval cannot accidentally include in-flight time or overstate coverage. This is a non-blocking clarification; behavior and tests otherwise make the gap handling implementable.

## Deviations
None.

## T07b addendum: in-process demo replay (28 Nov)
Opt-in flags on `python -m seclayer.live_runner`: `--demo-replay XX-SYN01` (only this synthetic registration), `--demo-replay-delay-s` (default 60), `--demo-replay-every-s` (optional repeat; default once per process start). After the delay the worker thread reuses `synthetic_replay_states` / `synthetic_watchlist` / `run_detection` from the T08 detector with `bypass_guard=True` and the current clock time (fresh times, so repeats are not suppressed), writes through `_DispatchStore`, and calls `dispatcher.dispatch(adapter.new)`, so subscribed webhooks fire from the layer process. Labels are unchanged (`SYNTHETIC: ` summary, `synthetic-` run_id, source `synthetic-replay`); a WARNING is logged at startup and at emission. No flag, no behaviour change; no contract change.
