// ESLint 9 flat config (P.99). Replaces .eslintrc.cjs, which ESLint 9 no
// longer reads, so `pnpm lint` had stopped linting anything. Same plugins and
// rules as before, plus three settings the existing code needs; each is
// explained next to it.
import js from "@eslint/js";
import tsPlugin from "@typescript-eslint/eslint-plugin";
import tsParser from "@typescript-eslint/parser";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";

const TS_FILES = ["**/*.{ts,tsx}"];

// Every shared config below applies to TypeScript sources only.
const forTs = (configs) =>
  configs.map((config) => ({ ...config, files: config.files ?? TS_FILES }));

export default [
  {
    // Same exclusions as the old ignorePatterns (gitignore-style, any depth).
    ignores: ["dist/**", "**/*.config.*", "**/test-setup.ts"],
  },
  ...forTs([
    js.configs.recommended,
    ...tsPlugin.configs["flat/recommended"],
    react.configs.flat.recommended,
    {
      plugins: { "react-hooks": reactHooks },
      rules: reactHooks.configs.recommended.rules,
    },
    {
      languageOptions: {
        parser: tsParser,
        ecmaVersion: "latest",
        sourceType: "module",
        parserOptions: { ecmaFeatures: { jsx: true } },
      },
      settings: { react: { version: "detect" } },
      rules: {
        "react/react-in-jsx-scope": "off",
        "react/prop-types": "off",
        "@typescript-eslint/no-unused-vars": [
          "warn",
          { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
        ],
        "@typescript-eslint/consistent-type-imports": "warn",
        // Plain quotes and apostrophes in JSX text are intended ("don't",
        // "Whole account") and React renders them correctly. Writing them as
        // HTML entities has produced literal "&apos;" on screen before.
        "react/no-unescaped-entities": ["error", { forbid: [">", "}"] }],
        // A case label kept apart from the next one only by a comment is a
        // deliberate grouping, not an accidental fallthrough.
        "no-fallthrough": ["error", { allowEmptyCase: true }],
        // Existing uses are test doubles and loosely typed API shapes:
        // visible as warnings, not blocking.
        "@typescript-eslint/no-explicit-any": "warn",
      },
    },
  ]),
];
