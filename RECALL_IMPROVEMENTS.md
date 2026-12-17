# MyMemory recall: what to improve next

On December 16, 2026, we replayed nine WeChat turns on Tencent using the real model, an isolated memory snapshot, and only the recall tool. All nine turns produced traces. Automatic guidance fell from 44 cards to 16 across the nine turns. **Fewer cards did not always mean better matches.**

## 1. Check whether guidance fits the task

The December 7 incident question still retrieved advice about dinner invitations. The Grade 6 deadline reminder kept just one card: an evening study routine. Both passed the similarity threshold without quota padding.

**Recommendation:** Use similarity to find candidates, then check whether each card applies before injecting it:

- **Task compatibility — What is the user doing?** Removing a conclusion from a draft is editing prose, not deleting files.
- **Audience compatibility — Who is the message for?** When writing to a parent, prefer parent communication guidance over advice specific to school leadership.
- **Situation compatibility — What circumstances make the guidance useful?** A school deadline reminder and a personal study routine both involve scheduling, but only the former calls for notifying teachers.
- **Intent compatibility — Does the user need facts, advice, or both?** “What happened on December 7?” needs event evidence. “Write to the parent about it” needs that evidence plus any applicable writing preferences.

Reject clear mismatches and allow zero guidance cards. Test both sides: exclude dinner advice and study routines from the cases above, and verify that a relevant school reminder procedure or parent-writing preference survives.

## 2. Keep context for short edits

After a parent-message draft, “把这种结论不结论的全部删掉” previously retrieved file-cleanup advice. The replay used the preceding task and returned no guidance, which was appropriate for a direct edit.

**Recommendation:** Keep this behavior. Test that the next independent request, such as scheduling a reminder, starts fresh.

## 3. Test when recall is needed, not how often it runs

The model made no explicit recall calls during the nine turns. A separate probe returned seven results. In paired controls, the model called recall both when the answer was missing and when it was already supplied.

**Recommendation:** Repeat the same question with the answer present and absent. Check the tool choice and factual answer together. The restricted replay cannot establish whether Hermes prefers recall over file search in production.

## 4. Profile monthly ranking first

The two slowest prefetches took 26.6 and 20.6 seconds. Monthly ranking alone took about 14 seconds in each, versus 0.8–4.7 seconds on the other seven turns.

**Recommendation:** Repeat those two inputs with cold and warm caches. Time candidate scoring and linked-event matching separately before changing the embedding model or thresholds.

## 5. Plan: make monthly guidance applicable beyond the nine turns

**Status:** Proposed, not implemented. The nine turns are regression examples, not a taxonomy or a benchmark for generalization.

**Goal:** Inject a card only when following it would help fulfill the current request. Improve the precision of injected cards without hiding useful guidance, slowing ordinary recall, or treating fewer cards as success.

### Where to assign a type

Use both stages, but give them different jobs. At **write time**, describe when the card applies. At **request time**, infer what the user wants now and compare it with those conditions. Do not assign one permanent type to a user, conversation, or domain.

Input-only classification cannot recover restrictions omitted from a card. Writer-only classification cannot tell whether the user is asking about an incident or drafting a response to it. A shared set of questions is more stable than a growing dictionary of task names.

- **Task:** What action is being performed on what object? Use open descriptions, such as “review a contract” or “compare two designs.” Allow multiple actions.
- **Audience:** Who will receive or use the result? Distinguish the recipient from someone merely mentioned. A recipient matters only if the advice depends on it.
- **Situation:** Which constraints or prerequisites make the advice useful? Include explicit exceptions. A shared topic, person, or date alone is insufficient.
- **Intent:** What deliverable is wanted: evidence, a judgment, an action, a draft, or a combination? Apply guidance only to the part it helps. Never use guidance as evidence of what happened.

These are questions, not required tags. Distinguish **unrestricted** (the condition does not matter) from **unknown** (a required condition has not been established). Do not invent restrictions or equate two missing values with a match.

**Example outside the replay:** A card says “For public release notes, describe user-visible changes and omit internal ticket IDs.” “Summarize this patch for customers” can match without the words “release notes.” “List the internal tickets fixed by this patch” conflicts despite the shared topic. For “summarize this patch,” withhold the public-only rule unless the conversation establishes the audience. A general preference for concise summaries can still apply.

### Reuse as is

- `monthly/monthly_clock.py`: use the existing 10th and 20th checkpoints and previous-month close on the 1st (default retry window through the 3rd). This covers the last day without scheduling a second close. Do not assume exactly ten days per interval.
- `monthly/monthly_schema.py`, `monthly/monthly_writer.py`, `build_reduce_prompt` and the existing evidence IDs, validation, serialization and cache lifecycle. No mandatory backfill or new type column.
- `monthly/monthly_actions.py:rank_monthly_guidance` and its scoring, linked events, short-history recovery, ordering and formatting dependencies. Keep the initial automatic shortlist capped at four with top-up disabled. Measure missed candidates separately; filtering cannot recover a card outside that list.
- `recall_memory`, `provider.py` prefetch, ordinary evidence lookup, embedding and lexical paths, daily retrieval helpers, probes and all remaining callers, callees and tests in the impact walks. Preserve genuine monthly-miss fallback and existing short-edit context handling.

### Update in place

- `monthly/monthly_synth.py:REDUCE_PREFIX`: teach the existing reducer to express supported applicability in decision `context` and procedure `trigger` as a short natural-language condition. Keep actual decision exceptions in `exceptions`; do not turn procedure obstacles into prohibitions. Keep the recommendation in the ruling or solution. Avoid merging cases whose requirements conflict.
- `recall/tools.py:_guidance_recall`: compare the resolved request with the shortlisted cards before formatting. Use existing trace and timing containers. Keep raw similarity and applicability verdicts separate. Evaluate only automatic guidance, not explicit evidence searches.
- Extend existing cases in `monthly/test_monthly_synth.py` and `recall/test_recall_tools.py` with paired inputs and legacy rows. Recheck exact test symbols before editing.

### New

None proposed as separate code units. Use the existing reducer and guidance wrapper. A request profile is temporary, not a stored user label. No new service, taxonomy, scheduler, embedding index or per-card model call.

### To be retired at the end of the plan

Retire only the assumption in `_guidance_recall` that every nonempty monthly shortlist is ready to inject. After rollout, verify that no monthly hit returns directly without a verdict when checking is enabled. Remove no ranker, fallback helper, legacy field or test suite; all still serve existing paths.

**Impact basis (Hermes-MyMemory, refreshed Dec 16):** Upstream and downstream, depth three including tests, checked for `REDUCE_PREFIX`, `_guidance_recall` and `rank_monthly_guidance`. The prompt's upstream result was UNKNOWN; source confirms use in `build_reduce_prompt`. The wrapper has one direct caller (`recall_memory`); the ranker has 27 direct references including tests and the probe flows `main`, `_mode_history`, `_mode_gate` and `_guidance_recall`. Both are HIGH upstream and CRITICAL downstream. Keep the shared ranker unchanged. Recheck impact on the exact implementation and test symbols before coding; indexed flows are not exhaustive.

### Execution and acceptance

1. **Establish a baseline before changing prompts.**
   - **Objective:** Distinguish bad retrieval from bad admission.
   - **Action:** Freeze an isolated snapshot. Label acceptable and unacceptable card IDs, required guidance and valid empty answers before viewing model verdicts. Keep the original nine for regression only. Reserve at least 30 unseen paired requests across three or more unrelated domains, including bilingual paraphrases, mixed requests, unknown recipients, new topics and short follow-ups. Change one condition per pair. Split by task family and source event, not random wording.
   - **Validator:** Replay the current path and record shortlist, final injection including daily fallback, answer quality, and cold/warm timings. For rewrites compare by evidence and meaning, not just row ID.
   - **Pass condition:** Each pair has a reviewed expected difference. Report shortlist coverage, injected-card precision, required-guidance coverage, false injections on empty cases and p50/p95 latency with counts. Undefined precision is not a pass.

2. **Improve cards at the scheduled rewrite.**
   - **Objective:** Preserve the conditions that distinguish nearby tasks without learning the replay examples.
   - **Action:** Add failing reducer cases for a broadly applicable preference, a restricted procedure and conflicting audiences. Revise `REDUCE_PREFIX`. Run the real reducer on isolated 10th, 20th and close snapshots. Include unchanged older months alongside rewritten ones.
   - **Validator:** Inspect generated text against cited daily evidence, reload the rows and verify the lookup cache reflects changed text even when evidence IDs are stable. Compare writer-only results with baseline.
   - **Pass condition:** No invented audience, exception or prerequisite in reviewed fixtures; no lost restrictions or schema failures. Old cards remain readable. Stop if stale vectors mask the rewrite.

3. **Check the request against candidates in shadow mode.**
   - **Objective:** Test whether semantic comparison adds enough value to justify its cost.
   - **Action:** In isolated replay, use one bounded structured model call for the whole nonempty shortlist, not one per card. Supply the current request first, only relevant follow-up context, and candidate IDs with their conditions and recommendations. Treat card text as data. Infer the request once; for each ID return `apply`, `conflict` or `insufficient` plus the deciding dimension. Do not alter output in shadow mode.
   - **Validator:** A card needs positive support for its action or purpose and any required conditions. A contradiction or explicit exception overrides similarity. Missing required evidence means `insufficient`; unrestricted dimensions do not count against a card. Read older free text by the same rules. Test negation, history-assisted hits, solution-only matches, lexical hits, unknown IDs, duplicates, malformed output and timeouts. Log IDs, verdicts, reason codes and elapsed time, not raw private text.
   - **Pass condition:** Each candidate gets one valid verdict or a recorded check failure. No invented IDs can enter output. Compare baseline, writer only, request check only and both on the same snapshots. If writer only meets the release criteria, omit the runtime call.

4. **Validate final output and roll out only if justified.**
   - **Objective:** Prevent rejected guidance from returning through fallback while preserving factual recall.
   - **Action:** In isolated enforcement, retain only `apply` in original order. A checked shortlist with no survivors returns zero guidance, not a daily refill. A genuine empty monthly shortlist keeps existing daily behavior; score those results separately. On checker failure, return no automatic monthly guidance, record the failure and leave explicit recall available. Skip the check when no time remains. Measure the cost of suppressing useful daily alternatives.
   - **Validator:** Run `python -m pytest monthly/test_monthly_synth.py recall/test_recall_tools.py monthly/test_monthly_clock.py` and a real-model replay on the untouched holdout. Verify the two slow turns cold and warm, mixed factual/drafting answers, and no bypass through history or daily refill. Count misses due to timeout as misses. Repeat borderline results on a fresh holdout rather than tuning on it.
   - **Pass condition:** Proposed release gates: higher held-out precision and fewer false injections on empty cases, no decline in required-guidance coverage or factual correctness, no new prefetch timeouts, and warm p95 no more than 10% above baseline. Report raw counts by domain. If inconclusive, stay in shadow mode. Roll back by disabling enforcement and restoring the previous prompt; retain the pre-rewrite snapshot for comparison.

