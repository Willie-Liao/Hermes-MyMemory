# MyMemory recall improvements

## Current conclusion

The latest tested design is a compatibility gate after candidate retrieval. It improves rejection of cards that are topically related but operationally wrong. It does not yet solve the larger problem of finding the correct card when body retrieval misses it.

The design should therefore keep two separate responsibilities.

- Retrieval finds a broad but bounded set of possible cards.
- Compatibility decides whether a card is applicable to the current request.

A compatibility score must not compensate for a failed task, audience, situation, intent, exclusion, or required condition.

## Latest tested method

The test used one structured request profile for each query. The profile contained these fields.

- `task` describes what the user is trying to do.
- `audience` describes who will receive or use the result.
- `situation` describes the circumstances that make the guidance useful.
- `intent` describes the requested outcome.
- `constraints` records explicit requirements.
- `exclusions` records explicit disallowed cases.

Cards store the same compatibility fields. The first four fields have cached vectors. The request fields are embedded once, then compared with the cached card vectors using centered cosine similarity. The body embedding is kept for final ordering after compatibility has admitted the cards.

### Compatibility equations

Let the structured fields be

\[
F = \{\text{task},\text{audience},\text{situation},\text{intent}\}.
\]

For field \(f \in F\), let \(q_f\) be the request vector and \(c_f\) be the card vector. The vectors are centered with the population mean direction \(\mu\) before comparison.

\[
\tilde q_f = q_f - (q_f \cdot \mu)\mu
\]

\[
\tilde c_f = c_f - (c_f \cdot \mu)\mu
\]

The centered cosine score is

\[
s_f(q,c) = \frac{\tilde q_f \cdot \tilde c_f}
{\lVert\tilde q_f\rVert\,\lVert\tilde c_f\rVert}.
\]

The gate does not sum these values into one compensating score. With calibrated minimum \(m_f\), a populated field passes independently when

\[
\operatorname{pass}_f(q,c) = [s_f(q,c) \ge m_f].
\]

The probe calibration selected a representative floor of \(m_f = 0.20\) for the field-minimum experiment. Floors should remain independently calibrated when the production card population or field coverage changes.

For a request with comparable field set \(K(q,c)\), the compatibility result is

\[
\operatorname{compatible}(q,c) =
\left(\bigwedge_{f \in K(q,c)} \operatorname{pass}_f(q,c)\right)
\land \neg X(q,c)
\land \neg N(c),
\]

where \(X(q,c)\) is an exclusion contradiction and \(N(c)\) is a negated card constraint. If the request has no comparable structured field, the card is rejected as `no_comparable_field`.

Exclusions and contradictions are vetoes. They cannot be offset by a high similarity score. Request constraints are supporting evidence unless the card explicitly contradicts them or claims a required condition that it does not satisfy.

The gate applies the fields independently.

1. An explicit card exclusion rejects the card.
2. An explicit request exclusion rejects a contradictory card.
3. A negated card constraint rejects the card.
4. A request constraint is checked as a supporting condition when the card makes that condition explicit. A generic card is not rejected merely because it does not repeat an incidental detail from the request.
5. Every specified compatibility dimension must clear its own minimum. A strong task score cannot compensate for a weak intent or audience score.
6. A missing required field is treated according to the card state. `any` is unrestricted, a populated field is comparable, and an unknown required field is not silently treated as a match.
7. Cards that pass compatibility are ordered by body similarity and the existing procedure and preference rules.

The compatibility gate can be written as a Boolean decision rather than a weighted total.

\[
\operatorname{admit}(q,c) =
\begin{cases}
0, & \text{if } X(q,c) \lor N(c),\\
0, & \text{if any required } f \text{ has } s_f(q,c) < m_f,\\
0, & \text{if no comparable field exists},\\
1, & \text{otherwise}.
\end{cases}
\]

For final ordering, let \(b(q,c)\) be the existing body similarity and let \(r(c)\) contain the existing procedure, preference, evidence, and quota ordering rules. The final output is ordered only over admitted cards.

\[
\operatorname{rank}(q,c) = r\bigl(b(q,c), c\bigr)
\quad\text{for } c \text{ such that } \operatorname{admit}(q,c)=1.
\]

The method does not make one live model call per card. The request profile is filled once and the remaining comparisons are local matrix operations and text veto checks.

## Measured result

The field-minimum and veto method was compared with the earlier weighted composite score on the same checkable active-card set.

- Weighted score method. 16 of 38 decisions were correct.
- Field minimums with exclusion and constraint vetoes. 20 of 38 decisions were correct.
- The result improved from about 42 percent to about 53 percent on that evaluated set.

The gain came mainly from rejecting decoys. In the evening-study subset, the weighted method produced 8 of 10 positive hits and 3 of 10 decoy abstentions. The field gate produced 6 of 10 positive hits and 7 of 10 decoy abstentions.

This is a precision improvement with a recall cost. It shows that independent floors and vetoes are more effective than allowing one strong dimension to compensate for another. It does not justify lowering the floors globally.

The evaluation also included positive families whose expected cards were absent from the active monthly index. Twenty `family_recipient` and `recall_workflow` cases were therefore target-absent and cannot be used to measure matcher quality. They expose a separate corpus coverage problem.

## Concrete failure examples

### Grade 6 deadline reminder

The request asked for a reminder to Grade 6 teachers about a Criterion D submission deadline. The body retriever selected a personal evening-study routine. Both cards are related to education, scheduling, and deadlines, so topical similarity allowed the study card into the shortlist.

The compatibility gate can reject that study card when its task, audience, or intent scores fail. It cannot recover the school-reminder card when that card never enters the shortlist.

### Over-specific request constraints

Some request profiles extracted details such as “every evening” or “after work” as hard constraints. Valid generic study guidance then failed because its compatibility object did not repeat those exact details.

The safe interpretation is to use constraints as vetoes when they contradict a card or when a card claims a required condition that is absent. Request-side detail that merely describes the desired context should support ranking and matching without demanding literal proof from every generic card.

### Sparse card metadata

Some cards have a useful task description but no audience, situation, or intent. Strict checks lose useful generic cards. Neutral treatment lets cards with broad topical similarity pass too easily. The matcher cannot resolve this ambiguity reliably without better card-side applicability text.

## Biggest obstacle

The largest obstacle is target-card recall before the compatibility gate. The gate improved decoy rejection, but many correct cards were absent from the candidate set. A stricter gate cannot fix a missing candidate, and a lower gate threshold would bring back the decoys that the new method successfully removed.

The problem has two parts.

- A target card exists but the body retrieval path misses it.
- A target card is not present in the active monthly index or lacks enough applicability metadata.

These must be measured separately. Otherwise a matcher change can appear ineffective because the corpus has no target, or appear successful because it returns a related card when the target was never retrieved.

## Scope of the current method

The tested field gate is suitable as the precision boundary for automatic guidance. It should remain separate from factual evidence recall and explicit user-requested searches. A compatibility failure should suppress automatic guidance, while an explicit evidence request should continue to use its existing retrieval behavior.

Body admission, after that gate, uses one dynamic cutoff on each lane. For decisions and for procedures separately, the cutoff is the mean of that kind's body scores plus three population standard deviations. A kind with fewer than two scores has no deviation cutoff. The fixed floors 0.31 and 0.39 are not used.

On the monthly probe, 78 queries and 117 cards, that cutoff made 42 of 58 checkable decisions correct, against 34 of 58 for the fixed 0.31 floor. The pass took 20.5 ms against 5.4 ms, and two evening-study targets that 0.31 returned abstained. On the daily probe, 534 active cards, the same rule made 21 of 58 decisions correct, against 31 of 58 for the fixed 0.39 floor. The mean cutoff was about 0.32 and the pass took 62.7 ms against 7.1 ms. Those measured costs are the ones this implementation keeps.
