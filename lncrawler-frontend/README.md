# React + TypeScript + Vite

This template provides a minimal setup to get React working in Vite with HMR and some Oxlint rules.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react/README.md) uses [Babel](https://babeljs.io/) for Fast Refresh
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react-swc) uses [SWC](https://swc.rs/) for Fast Refresh

## Linting and type checking

Linting uses [Oxlint](https://oxc.rs/docs/guide/usage/linter.html) (`.oxlintrc.json`), type-aware via the `oxlint-tsgolint` backend (TypeScript 7): `options.typeAware` and `options.typeCheck` are enabled, so one `oxlint` run reports lint findings and TypeScript diagnostics together. The rule set follows typescript-eslint's `recommended` + `recommendedTypeChecked`, as migrated from the previous ESLint flat config.

```sh
npm run lint       # constants check + i18n check + oxlint (type-aware, with type checking)
npm run typecheck  # standalone tsc -b --noEmit (TypeScript 7), for IDE/Vite parity
```
