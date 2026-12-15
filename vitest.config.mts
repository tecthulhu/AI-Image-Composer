import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    // Logic tests run in node; component tests opt into a DOM with
    // `// @vitest-environment jsdom` at the top of the file.
    include: ["tests/js/**/*.test.{ts,tsx}"],
  },
});
