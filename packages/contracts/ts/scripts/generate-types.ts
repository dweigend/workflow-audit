import { compile, type JSONSchema } from "json-schema-to-typescript";
import definitions from "../../schemas/v1/definitions.schema.json";

const output = Bun.file(new URL("../src/types.ts", import.meta.url));
const types = await compile(definitions as JSONSchema, "Definitions", {
  additionalProperties: false,
  bannerComment: "// Generated from schemas/v1/definitions.schema.json by bun run generate.",
  unreachableDefinitions: true,
  style: { printWidth: 100 },
});

if (process.argv.includes("--check")) {
  if (await output.text() !== types) {
    throw new Error("Contract types are stale. Run bun run generate in the TypeScript package.");
  }
} else {
  await Bun.write(output, types);
}
