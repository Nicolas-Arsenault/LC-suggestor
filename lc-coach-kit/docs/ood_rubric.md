# OOD / low-level design mock rubric

`app/llm.py` (`score_ood`) gives Claude this file to score OOD mock interviews (`app/mock.py`, type
`"ood"`). It follows how big-tech LLD / "machine coding" rounds are usually scored: Amazon's LLD round, and the
object-oriented rounds at Microsoft, Uber and Salesforce. You can edit it: the next report uses your version.

In each round you get a one-line prompt ("Design a parking lot."). The requirements are left vague on purpose.
Within about 50 minutes you are expected to:
1. pin down the scope;
2. name the entities and their responsibilities;
3. write the core classes in Python;
4. talk through the trade-offs.

Nothing runs. The app parses your code and lists its classes and relationships as facts.

Each axis gets a score from 1 to 4.

## Requirements & scope
Did you find out what to build before building it?
- **4:** Asks targeted questions about actors, the main use cases, the constraints (scale, concurrency, payment,
  …) and what is out of scope. States the agreed scope back and prioritises a core set. Covers nearly every
  requirement in the interviewer's spec, or knowingly leaves one out.
- **3:** Clarifies the main use cases and a few constraints. Misses one or two secondary requirements.
- **2:** Asks few questions and assumes a lot. Misses an important requirement, such as a concurrency or pricing
  rule.
- **1:** Starts coding straight away, or builds something different from what was asked.

## Object modeling
Are the right things classes, with the right responsibilities and relationships?
- **4:** The entities match the domain. Each class has one clear responsibility. Relationships (composition versus
  association, ownership, cardinality) are deliberate and explained. Enums for closed sets, interfaces or abstract
  classes where behaviour varies.
- **3:** The core entities are right. A responsibility is misplaced here and there, or a relationship is unclear.
- **2:** "God" classes or anaemic data holders, logic in the wrong place, important entities missing.
- **1:** No coherent model.

## Design quality
SOLID, patterns used for a reason, extensibility.
- **4:** Open for extension where change is likely, e.g. a new vehicle type or a new pricing strategy without
  editing existing classes. Patterns (Strategy, State, Observer, Factory, Singleton, …) are used only where they
  solve a stated need, and the reason is said out loud. Concurrency is addressed where the requirements imply it.
  Trade-offs are named.
- **3:** A generally sound design. One rigid spot, or a pattern used without being justified.
- **2:** Hard to extend: type switches, duplicated logic, tight coupling. Patterns are name-dropped or misused.
- **1:** The design breaks under the first follow-up.

## Code
The Python you wrote for the core of the design.
- **4:** Parses, idiomatic, clear names, type hints, the key methods implemented (not only signatures), sensible
  error handling. A short usage demo or walkthrough.
- **3:** Parses. Mostly complete, with small gaps or rough edges.
- **2:** Partly signatures only, inconsistent, or with logic errors in the core flow.
- **1:** Doesn't parse, or almost no code.

## Communication
- **4:** Drives the round: thinks out loud, explains each decision and its alternative, checks in with the
  interviewer, handles the follow-ups calmly with concrete changes to the design.
- **3:** Explains most decisions, with some silent stretches.
- **2:** Mostly silent or hard to follow. Needs prompting.
- **1:** Can't explain the design.

## Follow-ups
The 2 spoken follow-ups count toward **Design quality** (can the design absorb the change?) and **Communication**.

## Verdict
Computed by the app from the scores, with the same thresholds as the coding rubric:

| Verdict | Rule |
|---|---|
| Strong hire | average ≥ 3.5 |
| Hire | average ≥ 3.0 |
| Lean hire | average ≥ 2.5 |
| Lean no hire | average ≥ 2.0 |
| No hire | otherwise, or any axis at 1 |

## Evidence
Every score cites evidence:
- a `[mm:ss]` quote from the transcript;
- a line of your code;
- or a measured fact (parses / classes / relationships).

The measured facts are never contradicted.
