# Route performance investigation (2026-12-03)

## Measurements and limits

The cold frontend request (5.745 s) and warm request (1.704 s), including the
reported stage values, are field measurements supplied for this investigation.
I did not reproduce them in this workspace. The backend tests use mocked or
unavailable TomTom clients, and there is no checked-in representative,
TomTom-enabled cold-request benchmark. Therefore these notes identify paths to
measure; they do not establish a speedup or a one-second response target.

## Findings

- **TomTom pacing and waits:** `backend/tomtom.py` uses a shared request-rate
  limiter, defaults to 5 request starts per second, and defaults to an 8-second
  batch deadline (`RequestRateLimiter`, `TomTomClient`). The route handler caps
  candidate requests to four seconds of nominal rate capacity, or 20 at the
  default rate (`backend/api.py::_tomtom_route_query_limit`). Retry-After/429
  backoff shares that limiter. The batch's `rate_wait_seconds` and
  `http_seconds` are accumulated across worker tasks, not wall-clock stages;
  compare them with `tomtom_query_seconds` rather than adding them to the total.
  In-flight HTTP calls may outlive a batch deadline until transport timeout.
- **Traffic-segment selection and cache reuse:** The handler first selects
  candidate segments from three historical-prediction alternatives, then
  TomTom samples them against the request cap
  (`backend/api.py::_route_candidate_segment_ids`, `backend/tomtom.py`'s
  `get_flow_for_segments_concurrent`). The client checks its 60-second segment
  cache after sampling. Consequently, cache hits can leave outbound capacity
  unused without allowing later candidate segments into the batch. For 21–39
  queryable segments and a 20-query cap, integer-step sampling selects the
  first 20 rather than spreading across the full candidate list. Concurrent
  route requests can also issue duplicate requests for the same uncached
  segment because in-flight segment misses are not coalesced.
- **Graph weighting and adjacency:** On a TomTom-enabled request, the API
  creates candidate weighted edges and adjacency to generate candidate routes
  before traffic lookup, then joins and builds the weighted adjacency again for
  final routing (`backend/api.py`, candidate and final weighting sections).
  `join_snapshot_and_weight` copies/reweights the full edge DataFrame and
  `build_weighted_adjacency` creates an immutable edge object per graph edge
  (`backend/route.py`). The reported 0.651 s weighting stage is consistent with
  measuring this path, but does not isolate its two builds.
- **Repeated route searches and prediction work:** Candidate generation is
  followed by final multi-objective generation after live overrides. Each
  generation searches each objective, so a three-option request has up to six
  graph searches in the TomTom-enabled path. `predict_snapshot` also assembles
  and validates the full prediction frame per route request. The supplied
  0.135 s prediction stage suggests it is not the dominant part of the cold
  sample, but repeated work remains measurable.

## Safe follow-up diagnostics

Capture separate wall-clock durations for candidate join, candidate adjacency,
all candidate searches, limiter wait wall time, upstream HTTP wall time, final
join, final adjacency, and final searches. Also report candidate segment
count, selected count, cache hits, outbound starts/retries, final-route traffic
coverage, request completion status, and whether calls continued after the
batch returned. Compare those values across representative concurrent cold
and warm requests while checking identical routes, ETAs, prediction outputs,
and coverage.

Do not reuse or incrementally patch adjacency, expand the live segment set,
change TTLs, or coalesce in-flight work until equivalence tests cover observed
and synthetic reverse edges, parallel edges, route metrics, and traffic
coverage. No performance optimization was made as part of this investigation;
there is insufficient representative TomTom-enabled evidence to justify a
behavioral tradeoff.
