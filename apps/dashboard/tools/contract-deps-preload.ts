import { plugin } from "bun";

const ajv = Bun.resolveSync("ajv/dist/2020", `${import.meta.dir}/..`);

// The linked contracts source resolves ajv from the repository root. Point it at this
// package's copy, matching the Vite alias, so a standalone install is enough for tests.
plugin({
  name: "contract-deps",
  setup(build) {
    build.onLoad({ filter: /contracts\/ts\/src\/validation\.ts$/ }, async ({ path }) => ({
      contents: (await Bun.file(path).text()).replace('from "ajv/dist/2020"', `from ${JSON.stringify(ajv)}`),
      loader: "ts",
    }));
  },
});
