import type { GraphNode } from "@workflow-audit/contracts";

/**
 * Lucide-style 24×24 outline icons (drawn at stroke 1.75, square frames).
 * Each entry lists SVG elements as [tag, attributes].
 */
type Shape = [tag: "path" | "circle" | "rect" | "ellipse", attrs: Record<string, string | number>];
const p = (d: string): Shape => ["path", { d }];
const circle = (cx: number, cy: number, r: number): Shape => ["circle", { cx, cy, r }];
const rect = (x: number, y: number, width: number, height: number): Shape => ["rect", { x, y, width, height }];
/** Status frame shared by the state icons. */
const frame = rect(3, 3, 18, 18);

export const icons = {
  activity: [p("M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2")],
  arrowLeft: [p("m12 19-7-7 7-7"), p("M19 12H5")],
  copy: [rect(8, 8, 14, 14), p("M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2")],
  check: [p("M20 6 9 17l-5-5")],
  close: [p("M18 6 6 18"), p("m6 6 12 12")],
  external: [p("M15 3h6v6"), p("M10 14 21 3"), p("M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6")],
  search: [circle(11, 11, 8), p("m21 21-4.3-4.3")],
  database: [["ellipse", { cx: 12, cy: 5, rx: 9, ry: 3 }], p("M3 5v14a9 3 0 0 0 18 0V5"), p("M3 12a9 3 0 0 0 18 0")],
  flask: [
    p("M10 2v7.527a2 2 0 0 1-.211.896L4.72 20.55a1 1 0 0 0 .9 1.45h12.76a1 1 0 0 0 .9-1.45l-5.069-10.127A2 2 0 0 1 14 9.527V2"),
    p("M8.5 2h7"),
    p("M7 16h10"),
  ],
  chevronDown: [p("m6 9 6 6 6-6")],
  chevronUp: [p("m18 15-6-6-6 6")],
  expand: [p("m7 15 5 5 5-5"), p("m7 9 5-5 5 5")],
  collapse: [p("m7 20 5-5 5 5"), p("m7 4 5 5 5-5")],
  ok: [frame, p("m9 12 2 2 4-4")],
  warn: [p("m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"), p("M12 9v4"), p("M12 17h.01")],
  crit: [frame, p("m15 9-6 6"), p("m9 9 6 6")],
  neutral: [frame, p("M8 12h8")],
  unknown: [frame, p("M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"), p("M12 17h.01")],
  notEqual: [p("M5 9h14"), p("M5 15h14"), p("M19 5 5 19")],
  equal: [p("M5 9h14"), p("M5 15h14")],
  focus: [rect(9, 9, 6, 6), p("M3 7V5a2 2 0 0 1 2-2h2"), p("M17 3h2a2 2 0 0 1 2 2v2"), p("M21 17v2a2 2 0 0 1-2 2h-2"), p("M7 21H5a2 2 0 0 1-2-2v-2")],
  // Node kinds.
  user: [p("M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"), circle(12, 7, 4)],
  cpu: [rect(4, 4, 16, 16), rect(9, 9, 6, 6), p("M15 2v2M15 20v2M2 15h2M2 9h2M20 15h2M20 9h2M9 2v2M9 20v2")],
  wrench: [
    p("M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"),
  ],
  book: [p("M12 7v14"), p("M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z")],
  shield: [
    p("M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"),
    p("m9 12 2 2 4-4"),
  ],
  repeat: [p("m17 2 4 4-4 4"), p("M3 11v-1a4 4 0 0 1 4-4h14"), p("m7 22-4-4 4-4"), p("M21 13v1a4 4 0 0 1-4 4H3")],
  network: [rect(16, 16, 6, 6), rect(2, 16, 6, 6), rect(9, 2, 6, 6), p("M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"), p("M12 12V8")],
  bot: [p("M12 8V4H8"), rect(4, 8, 16, 12), p("M2 14h2M20 14h2M15 13v2M9 13v2")],
  gavel: [p("m14.5 12.5-8 8a2.119 2.119 0 1 1-3-3l8-8"), p("m16 16 6-6"), p("m8 8 6-6"), p("m9 7 8 8"), p("m21 11-8-8")],
  handoff: [p("m16 3 4 4-4 4"), p("M20 7H4"), p("m8 21-4-4 4-4"), p("M4 17h16")],
  layers: [
    p("M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"),
    p("m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"),
    p("m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"),
  ],
  question: [p("M7.9 20A9 9 0 1 0 4 16.1L2 22Z"), p("M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"), p("M12 17h.01")],
  zap: [
    p("M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z"),
  ],
  split: [p("M16 3h5v5"), p("M8 3H3v5"), p("M12 22v-8.3a4 4 0 0 0-1.172-2.872L3 3"), p("m15 9 6-6")],
} satisfies Record<string, Shape[]>;

export type IconName = keyof typeof icons;

/** One icon per node kind so identity never relies on color alone. */
export const kindIcon: Record<GraphNode["kind"], IconName> = {
  user: "user",
  llm: "cpu",
  tool: "wrench",
  skill_load: "book",
  verify_gate: "shield",
  loop_cluster: "repeat",
  orchestrator: "network",
  delegate: "bot",
  council_seat: "gavel",
  handoff: "handoff",
  context_transfer: "layers",
  review_interview: "question",
  trigger: "zap",
  decision: "split",
  gotcha: "warn",
};
