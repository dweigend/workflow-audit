// Start the built server on loopback unless HOST is set explicitly.
// adapter-node reads HOST when its entry module loads, so set it before importing.
process.env.HOST ||= "127.0.0.1";
await import("../build/index.js");
