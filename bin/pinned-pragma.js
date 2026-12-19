#!/usr/bin/env node
// pinned-pragma: every deployable declaration in a Solidity source pins one compiler version.
//
// A deployable declaration is a contract that is not abstract, or a library with a public or external
// function. A library of internal functions is compiled into the code that uses it and is never deployed on
// its own, and interfaces and abstract contracts are never deployed, so those may keep a version range. A
// pinned pragma names one exact version, `0.8.30` or `=0.8.30`; anything looser leaves the choice of compiler
// to whichever versions a machine has installed.
//
// The verdict comes from source text parsed by @solidity-parser/parser (the parser solhint and
// prettier-plugin-solidity are built on), never from a build: what a build produces depends on the compilers
// installed, and this check's verdict must not. validate runs it before its build.
//
// Usage: node pinned-pragma.js [<root>...]      (roots default to src)
//
// Each problem is printed `✗ <file>:<line>: <problem>`, at the line of the deployable declaration it is about, or
// for a file that does not parse, at the line the parser names. validate reads those lines as the problems of its
// check `pinned-pragma`, and a `// bao-validate-disable-next-line pinned-pragma <reason>` above the declaration
// exempts it there.
//
// Exit 0 when every deployable declaration pins one version; 1 otherwise.
"use strict";

const fs = require("fs");
const path = require("path");
const parser = require("@solidity-parser/parser");

const EXACT_VERSION = /^=?\s*\d+\.\d+\.\d+$/;

const paint = (code) => (text) => (process.stdout.isTTY ? `\x1b[${code}m${text}\x1b[0m` : text);
const red = paint("31");
const green = paint("32");

function solidityFiles(root) {
  return fs.readdirSync(root, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(root, entry.name);
    if (entry.isDirectory()) {
      return solidityFiles(full);
    }
    return entry.isFile() && entry.name.endsWith(".sol") ? [full] : [];
  });
}

function deployable(declaration) {
  if (declaration.kind === "contract") {
    return true;
  }
  return (
    declaration.kind === "library" &&
    declaration.subNodes.some(
      (node) => node.type === "FunctionDefinition" && ["public", "external"].includes(node.visibility),
    )
  );
}

// What is wrong with one source text, each problem with the number of the line it is at: one per deployable
// declaration and loose version pragma, or one for a text that does not parse. None means the file passes.
function examine(text) {
  let ast;
  try {
    ast = parser.parse(text, { loc: true });
  } catch (error) {
    if (error instanceof parser.ParserError) {
      const [first] = error.errors;
      return [{ line: first.line, text: `does not parse: ${first.message} (column ${first.column})` }];
    }
    throw error;
  }
  const versions = ast.children
    .filter((node) => node.type === "PragmaDirective" && node.name === "solidity")
    .map((node) => node.value);
  const loose = versions.filter((value) => !EXACT_VERSION.test(value));
  const problems = [];
  for (const declaration of ast.children) {
    if (declaration.type !== "ContractDefinition" || !deployable(declaration)) {
      continue;
    }
    const line = declaration.loc.start.line;
    const subject = `deployable ${declaration.kind} '${declaration.name}'`;
    if (versions.length === 0) {
      problems.push({ line, text: `${subject} has no solidity pragma` });
    }
    for (const value of loose) {
      problems.push({ line, text: `${subject} has pragma '${value}', which allows more than one compiler version` });
    }
  }
  return problems;
}

function main(argv) {
  const roots = argv.length === 0 ? ["src"] : argv;
  const files = roots.flatMap(solidityFiles).sort();
  let failed = false;
  for (const file of files) {
    for (const problem of examine(fs.readFileSync(file, "utf8"))) {
      console.log(red(`✗ ${file}:${problem.line}: ${problem.text}`));
      failed = true;
    }
  }

  if (failed) {
    console.log(red("deployable code must pin one exact compiler version, for example: pragma solidity 0.8.30;"));
    return 1;
  }
  console.log(green(`✓ every deployable contract and library pins one compiler version (${files.length} files)`));
  return 0;
}

process.exitCode = main(process.argv.slice(2));
