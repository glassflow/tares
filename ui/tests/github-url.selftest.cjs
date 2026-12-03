/*
 * Unit tests of src/githubUrl.ts and the links built on it: they follow the GitHub address /health gives,
 * and are github.com until it says otherwise. Exit 1 on any mismatch.
 * Run:  npm run test:github-url     (from ui/)
 */
const fs = require("fs");
const path = require("path");
const ts = require("typescript");

require.extensions[".ts"] = (m, file) => m._compile(ts.transpileModule(fs.readFileSync(file, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, file);
const SRC = path.join(__dirname, "..", "src");
const { githubUrl, setGithubWeb } = require(path.join(SRC, "githubUrl.ts"));
const { repoHref } = require(path.join(SRC, "editions/factory/brainDecisionsText.ts"));
const { commitHref } = require(path.join(SRC, "editions/factory/brainFoldersText.ts"));
const { sourceHref } = require(path.join(SRC, "editions/factory/brainAskText.ts"));
const { ownerName } = require(path.join(SRC, "api.ts"));

let pass = 0, fail = 0;
const eq = (label, got, want) => {
  if (got === want) pass++;
  else { fail++; console.log(`FAIL ${label}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`); }
};
const links = () => [
  githubUrl("o/n/pull/7"), repoHref("o/n"), commitHref("o/n", "abc1234"),
  sourceHref({ path: "a b.py", start_line: 3, end_line: 5 }, ["o/n"]),
];

setGithubWeb(undefined);
eq("default", links().join(" "), [
  "https://github.com/o/n/pull/7", "https://github.com/o/n", "https://github.com/o/n/commit/abc1234",
  "https://github.com/o/n/blob/HEAD/a%20b.py#L3-L5"].join(" "));
setGithubWeb("https://ghe.example.com/");
eq("another host, trailing slash cut", links().join(" "), [
  "https://ghe.example.com/o/n/pull/7", "https://ghe.example.com/o/n", "https://ghe.example.com/o/n/commit/abc1234",
  "https://ghe.example.com/o/n/blob/HEAD/a%20b.py#L3-L5"].join(" "));
setGithubWeb("");
eq("an empty answer keeps the last host", githubUrl("x"), "https://ghe.example.com/x");

for (const [from, want] of [
  ["https://github.com/o/n.git", "o/n"], ["https://ghe.example.com/o/n/tree/main", "o/n"],
  ["git@ghe.example.com:o/n.git", "o/n"], ["ghe.example.com/o/n", "o/n"], ["o/n.js", "o/n.js"], ["o/n", "o/n"],
]) eq(`ownerName ${from}`, ownerName(from), want);

console.log(`${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
