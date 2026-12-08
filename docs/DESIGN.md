# Dashboard design

The planned dashboard helps you move from a change in aggregate metrics to the
trace evidence behind it. The shell uses SvelteKit 5 and Tailwind CSS. ECharts
renders metrics, Svelte Flow renders GraphIR, and an ELK worker lays out graphs
off the main thread.

## Views

| View | What you can see or do |
| --- | --- |
| Overview | Compare token spend, cache hit rate, startup context overhead, and tokens per integrated commit by harness and time window. |
| Thread explorer | Inspect a read-only execution or orchestration graph, expand loop clusters, inspect evidence, and copy Mermaid. Offer a harness deep link when configured. |
| Skill analyzer | Compare observed and expected paths, inspect skill usage evidence and attribution, and review diff candidates and evaluation results. |
| Skill creator | Edit a procedural graph and preview the compiled skill and its harness projections before any changes to local files. |

Keep filters and selected evidence visible. Label cached input, fresh input, and
output on token bars. Use edge width for context change with a labeled unit in
the detail panel. Keep model request and execution values distinct, and label
review evidence with its regime version.

## Presentation

Use a compact layout with a clear type hierarchy and JetBrains Mono for
metrics, identifiers, and trace details. Share semantic tokens for surfaces,
text, focus, selection, and status across charts and graphs. Use text labels
and shapes alongside color. Provide a keyboard-accessible list of graph
evidence and keep it available on narrow screens.

Keep cloud analysis and write actions explicit. Show which evidence an analysis
request uses. A diff or projection preview shows the files and destinations
involved before the user decides whether to apply it.

For visible changes, verify the affected flow in a browser with anonymous
fixture data. Check keyboard access and narrow layouts, and capture screenshots
of the changed views for review.
