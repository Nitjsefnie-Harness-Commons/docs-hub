// ESLint flat config. Not a build step: public/*.js is served byte-for-byte (CONTRIBUTING.md).
// The extra rules guard public/app.js, one script with no modules, where a stray `var` or `==` hides.

import js from "@eslint/js";
import globals from "globals";

export default [
  {
    // The store holds published third-party HTML with inline scripts.
    ignores: ["store/**", "node_modules/**", ".venv/**"],
  },
  js.configs.recommended,
  {
    files: ["public/**/*.js"],
    languageOptions: {
      ecmaVersion: 2024,
      // index.html loads app.js as a plain script.
      sourceType: "script",
      globals: { ...globals.browser },
    },
    rules: {
      "no-unused-vars": ["error", { argsIgnorePattern: "^_", varsIgnorePattern: "^_" }],
      // "smart" keeps `== null`, which app.js uses on optional API fields.
      eqeqeq: ["error", "smart"],
      "no-var": "error",
      "prefer-const": "error",
    },
  },
  {
    files: ["tests/**/*.mjs"],
    languageOptions: {
      sourceType: "module",
      globals: { ...globals.node },
    },
  },
];
