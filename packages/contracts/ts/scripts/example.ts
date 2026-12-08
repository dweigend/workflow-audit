import trace from "../../fixtures/single-thread.json";
import type * as Contracts from "@workflow-audit/contracts";

const contracts: typeof Contracts = await import(new URL("../dist/index.js", import.meta.url).href);
const graph = contracts.parseContract("GraphIR", trace.GraphIR[0]);
console.log(contracts.graphIRToMermaid(graph));
