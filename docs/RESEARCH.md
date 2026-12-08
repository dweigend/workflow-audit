# Research Background

This document explains the research behind Workflow Audit's design. It is
written as an argument, not a bibliography: each section starts from a
practical problem, looks at what recent research says about it, and ends with
the design decision that followed. Design notes appear inline and are collected
in [section 6](#6-concept-to-code-matrix-design-notes-and-references), along
with the full references. For the personal background, see
[MOTIVATION.md](MOTIVATION.md). For the system itself, see
[ARCHITECTURE.md](ARCHITECTURE.md).

## 0. Starting Point: Why Token Usage Spirals in Complex Workflows

The project began with a plain observation from my own work. Complex agentic
workflows (variants, reviews, multi-reviewer panels, models checking models)
consume tokens far faster than the value they add, and they leave more code
behind than the task required. Each step is defensible. The total is not.

Two questions follow. First, what does current research say about where those
tokens actually go and how much of it is waste? Second, and more important for
anything meant to last: which analysis and control principles hold across model
generations? A finding about one model's failure rate is out of date within a
release cycle. A principle about how to measure, attribute, and intervene can
outlive several.

I anchor the discussion in 2026 research. Earlier work from 2025 appears only
where 2026 papers build directly on its vocabulary or methods. Its specific
failure rates describe models that no longer represent the frontier, and I
avoid quoting them as if they did.

## 1. Continuous Analysis and "Less Is More"

### Measuring before optimizing

Statistics teaches a habit that agent tooling often skips: describe the
distribution before you try to change it. For agent workflows, that means
knowing where tokens go in ordinary runs, not only in the dramatic failures.

Bai et al. ([arXiv:2604.22750](https://arxiv.org/abs/2604.22750)) provide the
clearest 2026 baseline. Analyzing trajectories from eight frontier models on
SWE-bench Verified, they find that agentic coding consumes roughly a thousand
times more tokens than code reasoning or chat, and that input tokens, not
output, drive most of the cost. Runs of the same task vary by up to 30× in
total tokens. Accuracy tends to peak at intermediate spend, so more tokens do
not reliably buy better results. Agents are also poor at predicting their own
cost: correlations top out around 0.39, with systematic underestimation.

That last point matters for design. If the agent cannot estimate its own spend,
the harness has to measure it from outside.

### Where the context goes before work starts

A large share of input tokens is spent before the agent does anything useful.
OpenRouter's November 2026 comparison of MCP, CLI, and Skills setups
([blog](https://openrouter.ai/blog/insights/mcp-vs-cli-vs-skills/)) measured
the same task under three configurations. A bare CLI used about 1.4k input
tokens. CLI plus a skill used about 3.3k. An MCP server with its 46 default
tools loaded up front used roughly 59.4k. Milvus's April 2026 analysis
([blog](https://milvus.io/blog/is-mcp-dead-cli-and-skills-for-ai-agents.md))
reaches a compatible conclusion from a practitioner angle: much of what a large
tool surface injects into context is schema, not work.

Neither source argues that MCP is useless. They show that startup context is a
first-order cost and that it is visible in the trace if you look.

### Measuring waste directly

Zeng et al. classify generated content that can be removed without losing useful
work. Their strict categories are `Restate`, `Duplicate-Fetch`, and `Padding`.
The reported 18% covers output tokens and includes detours, which were plausible
at the time and unnecessary in hindsight. Duplicate fetches typically account for
about 3–6% of measured waste cost across models. In a separate online experiment,
pruning restatements and padding removed 41–46% of Kimi-K3's reasoning on two
benchmarks, with small changes in solve rates. In more than 45% of tasks, one
agent's waste exceeded the entire output of another agent that solved the same
task. The same model can also produce different amounts of waste across
harnesses. [Zeng et al.](https://arxiv.org/html/2611.07238v1)

The overall bill is driven mainly by input. Cache reads dominated dollar cost
across phases in Bai et al.'s Sonnet 4.5 case study. Large tool results add input
when they arrive and keep adding cost as later requests carry them forward.
[Bai et al.](https://arxiv.org/html/2604.22750v3#S5)

That last observation is the one I keep returning to. Waste is not only a
property of the model. It is a property of the model in a harness, with a
particular set of tools, skills, and instructions. Those are things I control.

> **Design note — continuous, not episodic.** Every one of these findings is a
> distribution, and distributions drift. A one-time audit would show me a
> snapshot. Ingest therefore runs incrementally with watermarks and
> compaction-safe snapshots, and the audit engine runs its deterministic checks
> on every window: startup context and MCP schema overhead, cache behavior, loops,
> duplicate fetches, and orchestration friction.

> **Design note — subtraction first.** The removability framing suggests the
> most common fix is a deletion. When the audit engine flags a recurring pattern, the first
> candidate intervention is removing something: an unused tool server, a skill
> that loads but is never followed, a review stage that rarely changes the
> outcome. Adding a new instruction is the second resort.

## 2. Beyond Token Counts: Economics, Model Diversity, and Durable Principles

### Right-sizing

Token counts are a proxy. The real question is cost per useful outcome, and
that depends on routing. A deterministic script costs nothing per call. A small
model scoped to a narrow decision costs little. A frontier model is worth its
price only where its judgment changes the result. Without measurement, I tend
to route everything to the most capable model available, because it is the
safe default. It is also the expensive one.

### Why one self-steering model is not enough

A tempting simplification is to drop the harness and let one strong model
steer itself. That works poorly in practice for two reasons.

First, models currently have different strengths. One generation's best code
reviewer is not necessarily its best orchestrator or its fastest executor, and
the ranking changes with each release. A single-model setup either overpays for
tasks a cheaper model could handle or underperforms on tasks another model
does better.

Second, my work is often individual and exploratory. Model cards, prompting
guides, off-the-shelf skills, and generic harnesses are calibrated on
standardized tasks and benchmarks. Developing a new idea with a set of models
is not a standardized task. The relevant evidence is my own traces, which is
why the analysis has to run locally and continuously.

The durable question is not "which model is best?" It is "how do I tell, from
my own evidence, which component caused a problem?" That is a question of
attribution.

### Attribution: separating cause from propagation

Failure attribution research matured quickly in 2026. Its shared vocabulary
still comes from 2025 work: MAST
([arXiv:2503.13657](https://arxiv.org/abs/2503.13657)) supplied a taxonomy of
multi-agent failure modes, TRAIL
([arXiv:2505.08638](https://arxiv.org/abs/2505.08638)) a taxonomy for
localizing errors in traces, and Who&When
([arXiv:2505.00212](https://arxiv.org/abs/2505.00212)) the benchmark most
attribution methods are still evaluated on. The 2026 papers build on that
foundation and focus on a harder problem: errors propagate, so the step that
looks wrong is often not the step that went wrong.

FALAT (Rafi et al., [arXiv:2606.00765](https://arxiv.org/abs/2606.00765))
treats attribution as a hierarchical, dependency-guided search. Instead of
classifying each step in isolation, it asks whether correcting a candidate step
would be sufficient to recover the expected outcome. That separates the origin
of an error from the downstream steps it contaminated, and it identifies both
the responsible agent and the decisive step.

DeFA ([arXiv:2610.01256](https://arxiv.org/abs/2610.01256)) builds an explicit
event dependency graph across the trajectory, merging protocol relations with
semantic dependencies, and traces how suspect events propagate. Its most
practically relevant result is an integration: substituting DeFA for the
failure-analysis module of Trace2Skill
([arXiv:2603.25158](https://arxiv.org/abs/2603.25158)), a framework that
distills trajectories into reusable skills, improved accuracy by 6–15
percentage points on a spreadsheet benchmark. Better attribution produced
better skills.

Wang et al.'s survey of trajectory analysis
([arXiv:2612.05702](https://arxiv.org/abs/2612.05702)) frames the field as a
pipeline from failure attribution to enhancement. That framing matches the
loop Workflow Audit aims for: observe, attribute, intervene, and measure again.

> **Design note — structural before causal.** Causal attribution needs a
> reliable structure underneath it. The shared contracts define that structure: content
> hashes for every artifact, `requestedModel` and `executedModel` recorded
> independently, and a three-level skill signal (`mentioned`, `loaded`,
> `followed`) where each level requires its own evidence. A mention never
> implies a load, and a load never implies the instructions were followed.
> The skill analyzer's attribution then runs on an execution graph whose edges
> already encode
> dependencies, so propagation can be traced instead of inferred.

## 3. Tiered Analysis, Correlated Blind Spots, and Human-in-the-Loop

### A tiered budget

If diagnostics run continuously, they have to be cheap. The design target is a
three-tier split:

| Layer | Share of findings (target) | Mechanism | Token cost |
| --- | --- | --- | --- |
| Deterministic checks | 70–90% | Deterministic rules over normalized spans | None |
| Targeted model analysis | 10–30% | Model analysis of pruned outlier subgraphs, about 2–4k tokens each | Low, bounded |
| On-demand diagnosis | Under 5% | Full diagnosis on explicit request | High, opt-in |

These percentages are targets, not measurements. They will be checked against
real traces now that the deterministic audit engine runs end to end.

### Small judges, and where they fail together

Two 2026 lines of work support pushing decisions down the tiers. Xie et al.
([arXiv:2608.30005](https://arxiv.org/abs/2608.30005)) show that small
probe-based judges can match or exceed larger generative judges on
criterion-level rubric agreement. Rao and Callison-Burch
([arXiv:2609.29769](https://arxiv.org/abs/2609.29769)) compare lightweight
decision models with flash-tier LLM judges on atomic rubric criteria and find
the decision models 16–357× cheaper while trailing the LLM judges in only a
handful of comparisons.

Their title carries the warning: *wrong in the same places*. On the decision
models' high-confidence errors, the LLM judges agree with those errors over 85%
of the time, where independent errors would agree about half the time. A
second judge from a similar background does not catch the first judge's
mistakes. It repeats them.

This is the statistical core of the human-in-the-loop argument. Stacking more
automated judges improves throughput but not coverage of correlated blind
spots. Somewhere in the loop there must be a check that fails differently, and
for decisions about my own goals, that check is me.

Two narrower results shape the tier boundaries. A Cisco study of escalation
signals ([arXiv:2610.07354](https://arxiv.org/abs/2610.07354)) evaluates
signals such as semantic entropy for deciding when to route a case to a
stronger model, and catalogs the ways such evaluations mislead. And
*Feedback That Backfires*
([arXiv:2608.23651](https://arxiv.org/abs/2608.23651)) documents small-model
agents repeating a tool call they have just watched fail. That is a pattern
the deterministic layer can detect for free, and a reminder that small models need
tight scoping.

### Crystallization: promoting what recurs

When a model classification recurs reliably, it should stop costing tokens.
TraceCompiler (El Yadouni and Li,
[arXiv:2608.02680](https://arxiv.org/abs/2608.02680)) mines clusters of agent
traces for the same intent and compiles them into mostly deterministic
workflows, judged on fitness, precision, minimality, determinism, and
auditability. *Progressive Crystallization*
([arXiv:2607.07052](https://arxiv.org/abs/2607.07052)) treats agent exploration
as a discovery phase: behavior that is repeatedly validated is promoted to a
deterministic workflow, demoted automatically if it regresses, and the agent
stays available for new cases. In its production case study, per-incident
agent cost fell by more than 70%.

### Closed-loop debugging, with a gate

AgentDebugX (Zhu et al., [arXiv:2607.18754](https://arxiv.org/abs/2607.18754))
packages the full loop as an open-source toolkit: detect, attribute, recover,
rerun. It builds on the same group's 2025 AgentDebug work
([arXiv:2509.25370](https://arxiv.org/abs/2509.25370)). Workflow Audit borrows
the loop but deliberately places a person at the recover step. The reason is
not only safety. It is learning: a patch I approve with the evidence in front
of me teaches me something about my workflow, and a patch applied silently
does not.

> **Design note — promote rules, gate patches.** The audit engine keeps a path
> from model analysis to deterministic rules: a model classification that proves stable across windows can be
> rewritten as a deterministic rule. Model-based cross-checks prefer judges
> from different model families to reduce correlated errors. The skill analyzer
> never writes
> to skills or instructions. It emits evidence-linked patch candidates, and a
> `review_interview` node records the question, evidence, and decision when a
> human resolves one.

## 4. The Skill Lifecycle Gap: Authoring, Evaluating, and Pruning Skills

### The gap

That oversized Markdown skills are inefficient is not surprising. The more
interesting problem is the lifecycle around them. Models still struggle to
write good skills unaided. Once a skill exists, it is almost never evaluated,
iterated, or pruned. It simply accumulates. And raw Markdown is an inefficient
medium for describing a workflow with branches, gates, and scripts. What is
missing is a human-readable interface for authoring skills and an evaluation
harness that decides, on evidence, whether a skill helps or hurts.

### What a skill is, structurally

Xu and Yan's survey ([arXiv:2602.12430](https://arxiv.org/abs/2602.12430))
describes the skill abstraction: a directory centered on a `SKILL.md` with
YAML frontmatter, loaded through progressive disclosure, and distinct from
tool protocols such as MCP. The Agent Skills open standard
([agentskills.io/specification](https://agentskills.io/specification)) fixes
three levels of disclosure: metadata always in context, the skill body loaded
when triggered, and bundled resources pulled only when needed. In October 2026
the standard moved to the Agentic AI Foundation under the Linux Foundation,
which makes it a reasonable target for a vendor-neutral analyzer.

Anthropic's Claude Code team cataloged nine recurring skill categories in March
2026 (alongside the
[Claude Code skills documentation](https://code.claude.com/docs/en/skills)). For
analysis I collapse them into four structural types, because structure
determines what can be measured:

| Type | What it carries | Primary measurement |
| --- | --- | --- |
| Reference | Knowledge loaded on demand | Load cost versus use in the trace |
| Procedure | An ordered playbook | Planned-versus-actual conformance |
| Tool-backed | Scripts or CLIs that do the work | Script outcomes, tokens avoided |
| Gate | A verification or review checkpoint | Catch rate versus cost per run |

### Code before prose

The authoring guidance converges on one principle: move work out of prose and
into code wherever the work is deterministic. A few patterns recur in the
standard's best practices
([agentskills.io/skill-creation/best-practices](https://agentskills.io/skill-creation/best-practices))
and in practice:

- **Plan → Validate → Execute.** The model produces a structured plan, a
  script validates it, and only then does execution begin.
- **Two-stage population.** A script (for example a `populate.py`) gathers
  and structures the inputs first; the model reasons over the populated
  result instead of fetching it piecemeal.
- **Hooks versus scripts.** Hooks enforce a rule at a harness event whether or
  not the model remembers it. Scripts run when the skill calls them. Rules
  that must always hold belong in hooks.
- **Pull-based Level-3 playbooks.** Detailed material stays out of the body
  and is fetched only on the branch that needs it.

### Evaluating a skill

The only convincing evidence that a skill helps is an ablation. The same task
runs `with_skill` and `without_skill`, and the outcomes are compared on
success, tokens, and conformance. Following section 3, judges come from a
different model family than the agent under test, and each pair is judged
twice with positions swapped to control for order bias.

The lineage here is 2025 work on optimizing prompts and skills from traces,
notably GEPA ([arXiv:2507.19457](https://arxiv.org/abs/2507.19457)), and
Anthropic's `skill-creator`, which pairs skill authoring with evals. The DeFA
and Trace2Skill result from section 2 shows why attribution quality feeds
directly into skill quality.

> **Design note — a skill must earn its context.** The skill manager checks
> every skill
> against a startup budget and flags duplicates, broken links, hash drift, and
> unsafe trust settings before projecting it into any harness. The skill
> analyzer runs the
> A/B ablation and reports a verdict with its evidence. A skill that cannot
> show a benefit is a candidate for removal, consistent with section 1.

## 5. Closing the Loop: One Shared Graph

The pieces above only form a loop if they share a representation. Audit
findings, attribution, conformance checks, and skill authoring all describe
the same thing, a graph of steps and dependencies, and Workflow Audit uses one
format for all of them: a shared execution graph (`GraphIR` in the code).

The graph represents single-thread execution (`user`, `llm`, `tool`,
`skill_load`, `verify_gate`, `loop_cluster`) and multi-agent orchestration
(`orchestrator`, `delegate`, `council_seat`, `handoff`, `context_transfer`,
`review_interview`) in one schema. Four uses follow from that:

1. **Trace exploration.** The dashboard renders an audited run with Svelte Flow 2
   ([release notes](https://xyflow.com/blog/svelte-flow-2-major-release)) and
   ELKjs for layered layout, so a long multi-agent thread reads as a structure
   rather than a scroll.
2. **Compact export.** `graphIRToMermaid` in the contracts package serializes a pruned subgraph
   to Mermaid in under 300 tokens. That export is what targeted model
   analysis receives, and what fits in a pull-request comment.
3. **Visual skill creation.** In the skill manager, a procedure skill is drawn as a graph
   and compiled to a `SKILL.md` plus scripts. The graph is the source; the
   Markdown is generated.
4. **Planned versus actual.** The graph a skill was compiled from is its
   expected behavior. The skill analyzer overlays it on the observed execution graph and
   marks where they diverge.

The fourth use is where comprehension and diagnostics meet. A reviewer can see,
on one canvas, what was intended, what happened, and where the run left the
plan. That supports both purposes behind the project: catching recurring
failures and following an agent's decisions closely enough to learn from them.

## 6. Concept-to-Code Matrix, Design Notes, and References

### Concept-to-code matrix

| Research strand | Design principle | Components |
| --- | --- | --- |
| Token distributions and cost variance | Measure continuously from outside the agent | Ingest, audit engine |
| Startup context and tool-surface overhead | Audit schema cost; prefer CLI and skills where they suffice | Audit engine |
| Removable-waste taxonomies | Detect removable patterns deterministically; subtract first | Audit engine |
| Dependency-guided failure attribution | Encode dependencies in the graph; separate origin from propagation | Contracts, skill analyzer |
| Model diversity and right-sizing | Record requested and executed models; make routing configurable | Contracts, ingest, overlay |
| Small judges and correlated errors | Layered analysis; cross-family judges; human gate | Audit engine, skill analyzer |
| Crystallization of recurring behavior | Promote stable classifications to deterministic rules | Audit engine |
| Closed-loop debugging | Evidence-linked patch candidates, never silent rewrites | Skill analyzer |
| Skill structure and progressive disclosure | Budget checks, structural types, code before prose | Skill manager |
| Skill ablation | `with_skill` versus `without_skill`, position-swapped judges | Skill analyzer |
| Shared representation | One execution graph for audit, conformance, creation, export | Contracts, dashboard, skill analyzer, skill manager |

### Practitioner design notes and open questions

**Durable principles over model facts.** The design encodes how to measure,
attribute, and intervene. It encodes nothing about which model is good at what.
Model-specific knowledge lives in the private overlay as routing and budget
configuration, where it can be updated with each release without touching the
core.

**Exploration is not a benchmark.** Benchmarks measure standardized tasks.
Much of my work is exploratory, and the "right" amount of variation in an
exploratory session is not a fixed number. Workflow Audit reports distributions
and outliers relative to my own history rather than scoring runs against an
external target. How to separate productive exploration from waste in creative
work is an open question.

**Subtraction is the default.** Every intervention starts by asking what can
be removed. This follows from the waste research and from experience.

**Humans gate changes.** Correlated judge errors make a human check
statistically necessary. The learning argument makes it desirable even where
it isn't strictly necessary.

**Deliberate simplifications and non-goals.** Workflow Audit does not modify
any harness, does not run agents, and does not apply patches automatically. It
does not aim to be a general observability platform; OpenInference and similar
projects cover that ground, and an export adapter is a better fit than
reimplementation. The tier percentages and the 300-token export bound are
design targets to be validated, not established results.

**The public and private boundary.** The core contains no personal skills,
paths, or traces. If a check cannot be expressed without private
configuration, it belongs in the overlay. Public fixtures are synthetic or
anonymized while keeping the relationships the tests need.

**Open questions.** Can attribution methods evaluated on curated benchmarks
handle the messier, multi-harness traces of daily work? How stable are
crystallized rules across model upgrades? And how small can an ablation be,
for a single practitioner with limited runs, while still supporting a
decision?

### Curated references

#### 2026 research papers

- Bai, L., Pei, J., et al. *How Do AI Agents Spend Your Money? Analyzing and
  Predicting Token Consumption in Agentic Coding Tasks.*
  [arXiv:2604.22750](https://arxiv.org/abs/2604.22750)
- Zeng et al. *How Do AI Agents Waste Your Money?*
  [arXiv:2611.07238](https://arxiv.org/abs/2611.07238)
- Rafi, M. N., et al. *FALAT: Tracing Failures in LLM Agent Trajectories via
  Dependency-Guided Search.* [arXiv:2606.00765](https://arxiv.org/abs/2606.00765)
- *DeFA: Dependency-Guided Failure Attribution for LLM Agents.*
  [arXiv:2610.01256](https://arxiv.org/abs/2610.01256)
- *Trace2Skill.* [arXiv:2603.25158](https://arxiv.org/abs/2603.25158)
- Wang, J., Wang, Y., Chen, M., Xie, X., Chen, C., Mu, F., Liu, Z., Wang, Q.
  *A Survey for LLM Agent Trajectory Analysis: From Failure Attribution to
  Enhancement.* [arXiv:2612.05702](https://arxiv.org/abs/2612.05702)
- Xie et al. *Small Language Models as Judges for Rubric-Based Reinforcement
  Learning.* [arXiv:2608.30005](https://arxiv.org/abs/2608.30005)
- Rao, D., Callison-Burch, C. *Decision Models vs. LLMs as Rubric Judges:
  Cheaper, Faster, and Wrong in the Same Places.*
  [arXiv:2609.29769](https://arxiv.org/abs/2609.29769)
- *Evaluating Escalation Signals for LLM Routing: Targets, Controls, and Five
  Ways to Fool Yourself.* [arXiv:2610.07354](https://arxiv.org/abs/2610.07354)
- *Feedback That Backfires: Why Small Language Model Agents Repeat the Call
  They Just Watched Fail.* [arXiv:2608.23651](https://arxiv.org/abs/2608.23651)
- El Yadouni, S., Li, G. *TraceCompiler: Skill-Guided Mining and Compilation of
  LLM Agent Traces into Mostly Deterministic Workflows.*
  [arXiv:2608.02680](https://arxiv.org/abs/2608.02680)
- *Progressive Crystallization: Turning Agent Exploration into Deterministic,
  Lower-Cost Workflows in Production.*
  [arXiv:2607.07052](https://arxiv.org/abs/2607.07052)
- Zhu, K., et al. *AgentDebugX: An Open-Source Toolkit for Failure
  Observability, Attribution, and Recovery in LLM Agents.*
  [arXiv:2607.18754](https://arxiv.org/abs/2607.18754)
- Xu, R., Yan, Y. *Agent Skills for Large Language Models: Architecture,
  Acquisition, Security, and the Path Forward.*
  [arXiv:2602.12430](https://arxiv.org/abs/2602.12430)

#### Foundational lineage (2025)

Cited for vocabulary and method. Their reported failure rates describe earlier
models and are not used here as current baselines.

- Cemri et al. *Why Do Multi-Agent LLM Systems Fail?* (MAST)
  [arXiv:2503.13657](https://arxiv.org/abs/2503.13657)
- Zhang et al. *Which Agent Causes Task Failures and When?* (Who&When)
  [arXiv:2505.00212](https://arxiv.org/abs/2505.00212)
- Deshpande et al. *TRAIL: Trace Reasoning and Agentic Issue Localization.*
  [arXiv:2505.08638](https://arxiv.org/abs/2505.08638)
- Agrawal et al. *GEPA: Reflective Prompt Evolution Can Outperform
  Reinforcement Learning.* [arXiv:2507.19457](https://arxiv.org/abs/2507.19457)
- *AgentDiet: Improving the Efficiency of LLM Agent Systems through Trajectory
  Reduction.* [arXiv:2509.23586](https://arxiv.org/abs/2509.23586)
- Zhu, K., et al. *Where LLM Agents Fail and How They Can Learn from Failures*
  (AgentDebug). [arXiv:2509.25370](https://arxiv.org/abs/2509.25370)

#### Benchmarks and open standards

- OpenRouter. *MCP vs CLI vs Skills: What Each Costs in Context.*
  [openrouter.ai/blog/insights/mcp-vs-cli-vs-skills](https://openrouter.ai/blog/insights/mcp-vs-cli-vs-skills/)
- Milvus. *Is MCP Dead? CLI and Skills for AI Agents.*
  [milvus.io/blog/is-mcp-dead-cli-and-skills-for-ai-agents.md](https://milvus.io/blog/is-mcp-dead-cli-and-skills-for-ai-agents.md)
- Agent Skills specification.
  [agentskills.io/specification](https://agentskills.io/specification)
- Agent Skills authoring best practices.
  [agentskills.io/skill-creation/best-practices](https://agentskills.io/skill-creation/best-practices)
- Claude Code skills documentation.
  [code.claude.com/docs/en/skills](https://code.claude.com/docs/en/skills)
- Svelte Flow 2 release notes.
  [xyflow.com/blog/svelte-flow-2-major-release](https://xyflow.com/blog/svelte-flow-2-major-release)
- ELKjs layout engine. [github.com/kieler/elkjs](https://github.com/kieler/elkjs)

#### Open-source tooling references

- OpenInference: [github.com/Arize-ai/openinference](https://github.com/Arize-ai/openinference)
- ccusage: [github.com/ccusage/ccusage](https://github.com/ccusage/ccusage)
- cc-sessions-viewer: [github.com/jerrywu001/cc-sessions-viewer](https://github.com/jerrywu001/cc-sessions-viewer)
- hermes-otel: [github.com/briancaffey/hermes-otel](https://github.com/briancaffey/hermes-otel)
- agent-monitor: [github.com/donvito/agent-monitor](https://github.com/donvito/agent-monitor)
- crashlens: [github.com/crashlens/crashlens](https://github.com/crashlens/crashlens)
- claude-code-flow-visualizer: [github.com/oyekamal/claude-code-flow-visualizer](https://github.com/oyekamal/claude-code-flow-visualizer)
- T3 Code: [github.com/pingdotgg/t3code](https://github.com/pingdotgg/t3code)
