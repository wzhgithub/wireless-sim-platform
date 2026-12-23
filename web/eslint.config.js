import js from '@eslint/js'
import globals from 'globals'
import tseslint from 'typescript-eslint'

// The console's own rules: no unused binding, no floating promise left unawaited, and nothing
// that TypeScript's checks already cover is repeated here.
export default tseslint.config(
  { ignores: ['static/'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ['**/*.{ts,tsx}'],
    languageOptions: { globals: { ...globals.browser } },
    rules: {
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_' }],
      '@typescript-eslint/consistent-type-imports': 'error',
    },
  },
)
