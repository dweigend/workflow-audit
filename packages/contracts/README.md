# Workflow Audit contracts

The v1 Draft 2020-12 schemas live in [schemas/v1](schemas/v1). Each public
contract has a schema with a stable identifier and references the shared
definitions. Register all schema documents with an offline validator. The
identifiers serve as reference keys. The checked-in TypeScript types are
generated from the same definitions.

All wire objects use camelCase. Each top-level contract has `schemaVersion: 1`.
Omit unknown optional fields. Integer counters use the JSON safe-integer range.
Git object IDs are full hexadecimal SHA-1 or SHA-256 values. A diff digest is
SHA-256 over the diff bytes. Thread and evidence references are opaque IDs.

An observed model request and an observed execution use separate evidence
kinds. Consumers can classify a mismatch when evidence supports both model
values. CI, verification commands, targeted probes, and code inference retain
separate evidence records. Review consumers resolve a profile by ID and
version and decide whether evidence is current under that regime. Structural
validation preserves contradictory evidence and review results for analysis.
A strictest-verdict profile lists its accepted outcomes in `verdictOrder`, from
least strict to strictest. Observed reviews can omit revision fields when
historical evidence lacks them.

Procedural graphs can use `trigger`, `decision`, and `gotcha` nodes. A planned
`verify_gate` omits `result`, and a decision transition carries a `branch` with
a label and a condition. Edges can record a signed `contextDeltaTokens` change.
Graph node IDs must be unique and edge endpoints must exist. Delegations must
form a tree rooted at `rootThreadId`. Execution graphs can contain cycles.

Validate a decoded JSON value and render its graph in TypeScript.

```ts
import { graphIRToMermaid, parseContract } from "@workflow-audit/contracts";

const graph = parseContract("GraphIR", { schemaVersion: 1, nodes: [], edges: [] });
console.log(graphIRToMermaid(graph));
```

`parseContract` returns the input after validation and throws `TypeError` on
validation failure. `isContract` is a type guard. The Mermaid serializer is
pure and sorts by node ID and rendered edge data. Compact mode is the default.
It abbreviates node labels, drops edge labels, and caps the result at 299 UTF-8
bytes to bound token use for byte-based tokenizers. When cropping a graph with
edges, it renders a connected portion. Use `{ mode: "full" }` to
include all nodes, edges, and labels. Both modes throw `TypeError` for duplicate
node IDs or dangling edge endpoints.

Validate decoded JSON before consuming the Pydantic binding. `from_wire`
raises `jsonschema.ValidationError` for an invalid payload. `to_wire` emits and
validates a JSON-ready camelCase dictionary. Pydantic's `model_validate`
enforces the same schema and raises `pydantic.ValidationError`. Model attributes
use snake_case.

```sh
uv run python -c 'from workflow_audit_contracts import GraphIR; print(GraphIR.from_wire({"schemaVersion": 1, "nodes": [], "edges": []}).to_wire())'
```

The synthetic [fixtures](fixtures) cover all ten public contracts. Run the
TypeScript checks and built consumer example with `bun run check`. Run the
Python round-trip check with `uv run pytest packages/contracts/python`.
