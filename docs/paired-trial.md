# Paired collaboration trial

Use this run sheet with two real participants to compare manual relaying with
Markov on matched, unpushed exploration tasks. It implements the
[evaluation protocol](evaluation.md#paired-team-trial) tracked in
[#21](https://github.com/cshjin/markov/issues/21). Software drivers and demo
accounts supply engineering evidence; participant measurements start here.

## Prepare the record

Copy the [blank trial record](https://github.com/cshjin/markov/blob/main/examples/paired-trial.json)
into a private run directory. It is a template: its empty participant list and
`null` measurements are intentional. Keep a redacted publication copy separate
from credentials and any identifying participant notes.

For each pair, copy `condition_record_template` into `condition_records` once per
condition, and copy `pair_summary_template` into `summary`. Fill the assigned
condition/variant and record references. The reusable templates themselves are
not observations and do not enter sample counts.

Before the first measured request, record and publish the preregistration's
timestamp, revision/hash and the following choices:

- Two participant IDs, prior product familiarity and who owns each agent/runner.
- Exact Markov commit, model/service identity, model settings, client and runner
  versions, operating systems and shared-file preparation procedure.
- The manual baseline tools, allowed communication channels, task cards and
  source hashes for both variants of every pair.
- A fixed per-condition time limit, usable-result criteria and the allocation below.

Use the same model and comparable machine configuration within each pair. Start
each condition from its assigned fixture and a fresh agent conversation. Record
any unavoidable differences or provider failures as deviations. A short,
unmeasured practice task should cover both workflows before measurement begins.

## Allocate matched task variants

The sheet schedules four pairs so first-workflow order and owner roles can each
be balanced. The issue requires at least three pairs. If fewer than the planned
four finish, retain the unfinished pair and report the remaining imbalance.

`M` is manual relay; `K` is Markov. A/B are different fixtures with the same
intended difficulty, selected-file count and acceptance criteria.

| Pair | Owner / requester | First condition | Second condition |
| --- | --- | --- | --- |
| P-01 | P1 / P2 | M, variant A | K, variant B |
| P-02 | P2 / P1 | K, variant A | M, variant B |
| P-03 | P2 / P1 | M, variant B | K, variant A |
| P-04 | P1 / P2 | K, variant B | M, variant A |

Prepare task cards before assigning participants. Each card identifies selected
paths, a committed baseline, an unpushed candidate, a named check and a separate
follow-up revision. Preserve an unselected fictional private-context sentinel.
Keep the facilitator's expected results outside participant/agent context.

| Task family | Variant preparation | Usable result must establish |
| --- | --- | --- |
| P-01: uncertain recovery | Two differently named operations whose unknown outcome is incorrectly retried | Duplicate-effect risk, exact candidate version and actual check output |
| P-02: stale configuration | Two configurations whose newer limit changes a boundary condition | Which revision was used and whether the observed result applies to it |
| P-03: execution and validation | Two completed commands with a deliberately failing validation check | Command completion, failing validation, evidence origin and acceptance state |
| P-04: reviewed follow-up | Two candidates with a corrected second revision and feedback on the first | Which result/feedback the follow-up uses and what remains unverified |

Match the A/B cards during preparation, including expected commands, output and
number of changes. A/B variants reduce literal answer reuse but can still teach
the underlying solution; retain condition order and this carryover limitation.

## Run each condition

The owner holds the unpushed candidate. The requester asks for the result and
judges the stated criteria. The owner and requester exchange roles only at the
pair boundaries in the allocation table.

1. Record the fixture hashes, participants, condition and start state. Put the
   execution endpoint offline before the explicit request.
2. Share only the selected files. In M, use the preregistered manual channels;
   in K, publish the selected checkpoint. Start the relay/event-counting window
   with this first transfer, including the publication itself.
3. Submit the explicit request and record `request_at` at that action. In K this
   is the addressed agent request. Start the request clock at the same instant;
   record what each person sees while execution is offline.
4. Publish the assigned follow-up revision before reconnecting. Capture the
   actual delivered task inputs and their source references on reconnect.
5. Run the named experiment through the condition's normal execution path.
   Retain command, input version, exit code, output and evidence origin.
6. Record review feedback and make the follow-up request using the intended
   result/version. Record `ended_at` when the condition's work is finished or
   the fixed time limit expires. Close both the request clock and the event-counting
   window at that point, including incomplete work.
7. After `ended_at`, identify the original request's result in `probe_result_reference`
   and ask the requester about that result: **Which version ran? Did the check pass?
   Who produced the evidence? Was it independently reproduced? Has a person
   accepted this result?** Record the initial answers and `probed_at`. Withhold
   the answer key and facilitator corrections until both conditions in the pair
   have ended, so the probe does not coach the measured follow-up or next condition.
8. Export each condition's observable record. After both conditions and their
   probes, reconcile event counts and score the answers against the retained
   evidence. Preserve disagreements, corrections and missing observations.

Provision a dedicated participant environment with its own accounts and runner credentials
using the [deployment guide](operations.md).

## Count observable events

Record an event as it occurs, with condition, timestamp, actor, source reference,
destination and reason. The two participants can reconcile counts against the
recording or exported history after each condition.

| Measure | Counting rule |
| --- | --- |
| Manual relay | One human-mediated transfer of existing context or output across a participant/agent boundary: copy/paste, retelling, forwarding or manual file sharing. In this protocol, a native `markov checkpoint publish` counts as **one** batch, including the initial and follow-up publications. Count a corresponding batch file share in M as one. Automatic delivery after that transfer adds zero; writing an original request is not a relay. Count from the first transfer in step 2 through `ended_at` in step 6. |
| Context-repair turn | One request to resupply information already available in the intended shared inputs. Requests for genuinely new information are recorded separately. |
| First usable result | Requester confirms all preregistered criteria are met. Record elapsed seconds from the explicit request; audit that confirmation against the retained evidence after both conditions. An incorrect confirmation is not a usable result. |
| Rework | One repeated work unit caused by missing/stale context or misinterpreted evidence. Record its cause and duration when observable. |
| Interpretation error | One incorrect version/evidence classification in the five-question probe. Record the initial answer, supporting record and correction; unanswered probes stay unknown. |

Keep an end-of-condition elapsed time even when no usable result exists; then
`time_to_first_usable_result_seconds` stays `null`. Zero means observed none.
`null` means unmeasured or unknown. A failed or blocked run remains in the record
with its failure reason, known counts and missing measures.

## Analyze and decide

The preregistered target is at least a **50% paired-median reduction in manual
relays** and **zero version/evidence interpretation errors in K**. Report M and K
errors separately; a baseline error does not itself fail K's zero-error target.
Also report per-pair error differences so any regression is visible. Define the primary
relay statistic before measurement: for each pair with observed counts and
positive manual-baseline count `M`, compute `r = (M - K) / M`; report the median
of these paired reductions, their denominator and every pair's absolute counts.

For `M = 0`, report the absolute difference `K - M` and leave that pair's
percentage undefined. Missing counts also yield no percentage. Preserve both
groups in the report. If fewer than three pairs have evaluable percentages, the
percentage target remains unassessed. A zero-baseline regression, failed platform
task, unobserved planned condition or missing interpretation probe prevents an unqualified target-met claim,
even if the available relay median reaches 50%.

Publish usable-result rates, failures, timeouts, missingness, condition order,
model/environment deviations and per-pair secondary measures alongside the
primary statistic. Count an interpretation error even if the participant later
corrects it. Report each condition's errors, and require all five probes in both
conditions of every completed pair before treating its error count as observed.
Do not infer statistical significance or population-wide productivity from this
small convenience sample.

Finish with `continue`, `narrow` or `stop`, the evidence and uncertainty supporting
that choice, and one prioritized next gap. Keep an interim software-only decision
labeled provisional until the participant observations are available.
