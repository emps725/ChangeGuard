# Evaluation data contract (proposed; Members 3 and 4 have not approved it)

## Scenario manifest
JSON matching `manifest.Manifest`. One file per split. Synthetic examples:
`tests/evaluation_scenarios/`. They are invented and measure nothing.

- `component` = repository-relative file path.
- `changed_components`: files the mutation changes.
- `impacted_components`: other files **observed** to be affected. `null` if not
  established, `[]` if nothing else is. A dependency path alone is not ground truth.
- `ground_truth_source`: how it was observed (for example, the test that failed).
- Commits are full hashes. Held-out scenarios are not used to tune anything.

## Needed from others
| Owner | Item |
|---|---|
| All | Mutation scenarios and agreed ground truth (DEC-008) |
| Member 3 | A loader: `Scenario -> ScenarioInputs` (request and commit-bound reader); isolated test execution that establishes ground truth |
| Member 4 | Coordination, review of the output columns, charts |
| Member 1A | `SingleLLMAgent` with its prompt version; real code and dependency agents; provider adapters |

## Running
`runner.evaluate(manifest, methods, load, split=..., run_id=...)`, then
`runner.write_results(folder, records)`. Held-out data also needs
`allow_held_out=True`. Latency and timestamps vary between runs; pass `clock` and
`now` to regenerate identical files.

## Reading the numbers
- Empty CSV cell / JSON `null`: not measured or undefined. Never zero.
- `mock_model` or `synthetic` true: not a research result.
- "Unsupported" means: not in ChangeGuard's validated static view. D publishes only
  from that view, so its rate is zero by construction; it is not accuracy.
- D currently takes its components from the graph alone, so it cannot find a
  component that B misses.
- A and C make one request (at most 4,000 input tokens); D makes up to three.
