export type TokenKind =
  | "plain"
  | "keyword"
  | "string"
  | "comment"
  | "number"
  | "type"
  | "decorator"
  | "variable"
  | "key";

export interface CodeToken {
  kind: TokenKind;
  text: string;
}

const LANGUAGE_LABELS: Record<string, string> = {
  py: "Python",
  python: "Python",
  ts: "TypeScript",
  tsx: "TSX",
  js: "JavaScript",
  jsx: "JSX",
  mjs: "JavaScript",
  cjs: "JavaScript",
  sh: "Bash",
  bash: "Bash",
  zsh: "Zsh",
  shell: "Shell",
  fish: "Fish",
  md: "Markdown",
  markdown: "Markdown",
  json: "JSON",
  jsonc: "JSONC",
  yaml: "YAML",
  yml: "YAML",
  toml: "TOML",
  sql: "SQL",
  html: "HTML",
  xml: "XML",
  svg: "SVG",
  css: "CSS",
  scss: "SCSS",
  rs: "Rust",
  rust: "Rust",
  go: "Go",
  golang: "Go",
  java: "Java",
  kt: "Kotlin",
  kotlin: "Kotlin",
  swift: "Swift",
  c: "C",
  cpp: "C++",
  "c++": "C++",
  h: "C/C++",
  diff: "Diff",
  patch: "Patch",
  dockerfile: "Dockerfile",
  docker: "Dockerfile",
  ini: "INI",
  env: "ENV",
  graphql: "GraphQL",
  text: "Plain Text",
  txt: "Plain Text",
  plain: "Plain Text",
};

export function formatLanguageLabel(lang: string): string {
  const clean = lang.trim();
  if (!clean) return "Code";
  const mapped = LANGUAGE_LABELS[clean.toLowerCase()];
  if (mapped) return mapped;
  return clean.length <= 4 ? clean.toUpperCase() : clean;
}

const KEYWORDS = new Set([
  "async", "await", "break", "case", "catch", "class", "const", "continue", "def", "default",
  "del", "elif", "else", "enum", "export", "extends", "false", "finally", "fn", "for", "from",
  "function", "if", "impl", "import", "in", "interface", "is", "lambda", "let", "match", "new",
  "none", "None", "null", "or", "and", "not", "pass", "pub", "raise", "return", "self", "static",
  "struct", "super", "switch", "this", "throw", "true", "True", "False", "try", "type", "typeof",
  "undefined", "var", "void", "while", "with", "yield", "SELECT", "FROM", "WHERE", "INSERT",
  "UPDATE", "DELETE", "JOIN", "CREATE", "TABLE", "ORDER", "BY", "LIMIT",
]);

const TOKEN_PATTERN =
  /(\/\/[^\n]*|#[^\n]*|\/\*[\s\S]*?\*\/|"(?:\\.|[^"\\])*"(?=\s*:)|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|@[A-Za-z_][A-Za-z0-9_.]*|\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g;

export function tokenizeCode(code: string, lang: string): CodeToken[] {
  const normalized = lang.trim().toLowerCase();
  if (!code || normalized === "text" || normalized === "txt" || normalized === "plain") {
    return [{ kind: "plain", text: code }];
  }

  const isConfigLang = normalized === "yaml" || normalized === "yml" || normalized === "toml" || normalized === "json" || normalized === "jsonc";
  const tokens: CodeToken[] = [];
  let lastIndex = 0;
  TOKEN_PATTERN.lastIndex = 0;

  let match: RegExpExecArray | null;
  while ((match = TOKEN_PATTERN.exec(code)) !== null) {
    if (match.index > lastIndex) {
      tokens.push({ kind: "plain", text: code.slice(lastIndex, match.index) });
    }
    const text = match[0];
    const after = code.slice(match.index + text.length);
    let kind: TokenKind = "plain";
    if (text.startsWith("//") || text.startsWith("/*") || (text.startsWith("#") && normalized !== "css" && normalized !== "scss")) {
      kind = "comment";
    } else if (text.startsWith('"') && /^\s*:/.test(after)) {
      kind = "key";
    } else if (text.startsWith('"') || text.startsWith("'") || text.startsWith("`")) {
      kind = "string";
    } else if (text.startsWith("@")) {
      kind = "decorator";
    } else if (text.startsWith("$")) {
      kind = "variable";
    } else if (/^\d/.test(text)) {
      kind = "number";
    } else if (isConfigLang && /^\s*[:=]/.test(after)) {
      kind = "key";
    } else if (KEYWORDS.has(text)) {
      kind = "keyword";
    } else if (/^[A-Z][A-Za-z0-9_]*$/.test(text) && text.length > 1) {
      kind = "type";
    }
    tokens.push({ kind, text });
    lastIndex = match.index + text.length;
  }

  if (lastIndex < code.length) {
    tokens.push({ kind: "plain", text: code.slice(lastIndex) });
  }
  return tokens;
}

export const TOKEN_CLASSES: Record<TokenKind, string> = {
  plain: "",
  keyword: "text-violet-600 dark:text-violet-400 font-medium",
  string: "text-emerald-700 dark:text-emerald-400",
  comment: "text-[var(--fg-muted)] italic",
  number: "text-amber-600 dark:text-amber-400",
  type: "text-sky-600 dark:text-sky-400",
  decorator: "text-pink-600 dark:text-pink-400",
  variable: "text-cyan-700 dark:text-cyan-400",
  key: "text-indigo-600 dark:text-indigo-300 font-medium",
};
