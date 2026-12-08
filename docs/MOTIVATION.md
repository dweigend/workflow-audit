# Why I Built Workflow Audit

This is the practitioner's account of the project: what kept going wrong in my
own agentic work, and why the answer took the shape of a diagnostics tool
rather than another agent. The research that informed the design is in
[RESEARCH.md](RESEARCH.md); the system itself is described in
[ARCHITECTURE.md](ARCHITECTURE.md).

## 1. The Token-Efficiency Problem

The first thing I noticed was cost, and it was not where I expected it.

Models are remarkably good at producing. That is their strength, and it is also
the trap. Generating five variants of a component takes one sentence. Running a
review takes another. Sending the result through a panel of reviewers, or
having one model check another, feels like diligence. Each step is cheap to ask
for and easy to justify.

Chained together, they form what I think of as a production cascade. Every
stage reads the full output of the stage before it, adds its own, and passes
the larger bundle on. Input tokens pile up faster than output tokens, because
the same context gets re-read at every hop. The code grows too: variants that
were never deleted, defensive layers added by a reviewer that the next reviewer
then defends. At the end I had a working feature, a large bill, and a codebase
I understood less well than when I started.

I don't want to give up the variants or the reviews. Spec-driven building
benefits from them, and creative experimentation needs room to try things that
won't survive. What I want is a balance: efficient building and open-ended
exploration, without paying for either in bloat or runaway tokens. That balance
is impossible to hold by feel. It has to be measured.

## 2. Continuous Analysis and Less Is More

My background is in data science and statistics. The reflex that comes with it
is simple: you don't understand a system until you've looked at its data, and
you don't understand a changing system unless you keep looking.

Agentic workflows are changing systems. Models update, harnesses ship new
defaults, skills accumulate, and my own habits drift. A single audit tells me
what happened last Tuesday. It doesn't tell me whether the retry loop I fixed
has come back, or whether a new skill made things better or merely different.
Reading transcripts by hand stops working after the first few dozen threads.

So the core idea of Workflow Audit is that diagnostics should be a fixed,
built-in function of the harness, as routine as logging. Ingest runs
incrementally. Deterministic checks run first, at no token cost. Only the
outliers get passed to a model, and only when the cheaper layers can't explain
them.

I want to be precise about the goal. It is not to optimize the harness in the
abstract, chasing a lower number on a dashboard. It is to find the failures
that actually recur in my work and intervene where they occur. In my
experience, the right intervention is usually small. Often it is a deletion: a
skill that loads but is never followed, an MCP server whose tool schemas cost
more context than the work it does, a review stage that rarely changes the
outcome. Less is more is not a slogan here. It is the most common finding.

## 3. Reviews as Comprehension, Not Rubber-Stamping

Code review in an agentic workflow is harder than it looks, and bug hunting is
the easy part.

The hard part is understanding what was decided. An agent working from a spec
makes dozens of choices along the way: how to split a module, which edge cases
to handle, which abstractions to introduce, which requirements to quietly
reinterpret. Some of those choices are good. Some drift from what I meant. A
diff shows the result of those choices but hides the reasoning, and a green CI
run says nothing about whether the architecture still matches my intent.

When I can't see the decisions, I end up doing one of two things. I re-derive
everything myself, which defeats the purpose, or I approve without really
understanding, which defeats it more quietly. Neither lets me learn.

I want to think along with the agent. That means seeing the plan and the
execution side by side, seeing where they diverged, and seeing which of my
review stops led to which follow-up. This is why the shared execution graph
records orchestration as well as execution, including the moments
where a reviewer stopped and asked me to decide. A review should leave me
understanding the system better than before. Otherwise I'm only the last
approval step.

## 4. Multi-Harness Drift, Rotating Strengths, and Creative Work

I don't work in a single harness. I run Claude Code, Codex CLI, and Antigravity,
often side by side through T3 Code, and each has its own logs, conventions, and
ideas about context. Instructions that behave well in one quietly degrade in
another. Reviews that span several agents are hard to reconstruct afterward.
That drift is a real cost, and no single vendor's tooling is placed to see it.

The obvious objection is: why not let one strong model steer itself, with no
harness at all? I've come to think that falls short, for three reasons.

**Economics.** Not every task needs a frontier model. A large share of what an
agent does is deterministic and is better done by plain code. Much of the rest
can go to a smaller, cheaper model if the task is scoped well. Right-sizing
only works if you can see which tasks are which.

**Rotating strengths.** Models have genuinely different strengths right now.
One is a careful code reviewer, another a better orchestrator, a third simply
fast at execution. Those strengths shift with every model generation. Whatever
I learn about a specific model has a short shelf life. So the question I care
about is: which analysis and control principles stay true across model
generations? Those are the things worth building into a tool.

**Individual, creative work.** Model cards, prompting guides, off-the-shelf
skills, and generic harnesses are tuned for standardized tasks. My work often
isn't standardized. Developing a new idea, in code or elsewhere, is an
individual collaboration between one person and a set of models, and general
advice doesn't cover it. The only evidence that fits is my own. That makes
continuous local analysis more important, not less.

Skills sit at the center of this. Writing a bloated Markdown skill and finding
it inefficient is not news. What still strikes me is everything around it:
models struggle to write good skills on their own, written skills are almost
never evaluated, iterated, or pruned, and raw Markdown is a clumsy format for
describing complex workflows. What I want is a human-readable interface for
skills, plus evals, so I can write a skill, test it, and decide on evidence
whether it helps or hurts.

## 5. Why Public Core and Private Overlay Is Non-Negotiable

A tool that reads my agent traces sees nearly everything: project names,
paths, half-formed ideas, credentials that slipped into a log. I want to
publish the engine, because the problems it addresses are common. I will not
publish my workflows.

The answer is a strict three-layer split, and it shapes the code rather than
sitting on top of it as a policy:

- **The public core** is the generic engine, the versioned contracts,
  config-driven adapters, declarative policy profiles, and synthetic fixtures.
  It contains no personal skills, rules, or paths. A fresh checkout runs on
  public fixtures alone.
- **The private overlay** is a second, private repository or a user config
  directory. It holds adapter paths, budgets, model routing, review regimes,
  deployment settings, and my canonical skill catalog and global instructions.
  It is loaded by explicit layering: core defaults, then the overlay, then CLI
  flags.
- **The local runtime** never touches Git: the analytical store, watermarks,
  compaction-safe snapshots, raw traces, and credentials.

This separation does more than protect privacy. It forces every adapter and
every check to be configurable, which keeps the core honest about what is
generic and what was only ever true of my setup. If a check can't be expressed
without a private path, it belongs in the overlay.

---

Workflow Audit is a work in progress. The shared contracts, session ingest,
and the deterministic audit engine exist today; the dashboard, skill analysis,
and the skill creator follow. The [README](../README.md) tracks what runs now.
