"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const {suggestPubMed} = require("../guest_suggest.js");

test("group intervention alternatives, require disease, no implicit trial", () => {
  const {concepts, candidates, unresolved} = suggestPubMed("菌群移植治疗溃疡性结肠炎");
  assert.deepEqual(unresolved, []);
  assert.deepEqual(concepts.map(c => c.source), ["菌群移植", "溃疡性结肠炎"]);
  const [first, second] = candidates;
  assert.equal(first.kind, "recommended");
  assert.match(first.query, /^\("fecal microbiota transplantation" OR "faecal microbiota transplantation" OR FMT\) AND "ulcerative colitis"$/);
  assert.equal(second.kind, "narrower");
  assert.equal(second.query.replaceAll("[Title]", ""), first.query);
  assert.match(second.reason, /标题.*漏/);
  assert.equal(second.query.match(/\[Title\]/g).length, 3);
});

test("explicit trial design adds a separate group, repeated aliases count once", () => {
  const draft = suggestPubMed("FMT 治疗溃疡性结肠炎的随机对照试验");
  assert.deepEqual(draft.unresolved, []);
  assert.equal(draft.concepts.length, 3);
  assert.match(draft.candidates[0].query, /FMT\) AND "ulcerative colitis" AND \("randomized controlled trial" OR "randomised controlled trial" OR RCT\)$/);
  assert.equal(suggestPubMed("菌群移植 (FMT) 与 RCT").concepts.length, 2);
});

test("relax duration while preserving the second concept", () => {
  const [first, second] = suggestPubMed("sleep duration and memory").candidates;
  assert.equal(first.query, '"sleep duration" AND memory');
  assert.equal(second.kind, "broader");
  assert.equal(second.query, "sleep AND memory");
  assert.match(second.reason, /sleep duration/);
});

test("recombine unrelated terms and retain unlisted English words", () => {
  const draft = suggestPubMed("How does blue light affect working memory in adults?");
  assert.equal(draft.candidates[0].query, '"blue light" AND "working memory" AND adults');
  assert.deepEqual(draft.unresolved, ["blue light"]);
  assert.equal(suggestPubMed("运动对老年人血压的影响").candidates[0].query,
    'exercise AND "older adults" AND "blood pressure"');
  const mixed = suggestPubMed("X-FMT2 与失眠");
  assert.equal(mixed.candidates[0].query, "X-FMT2 AND insomnia");
  assert.deepEqual(mixed.unresolved, ["X-FMT2"]);
});

test("surface unknowns without inventing translations or executing pasted syntax", () => {
  const partial = suggestPubMed("星砂词甲与睡眠质量");
  assert.deepEqual(partial.unresolved, ["星砂词甲"]);
  assert.equal(partial.candidates[0].query, '"sleep quality"');
  assert.ok(partial.candidates.every(c => c.reason.includes("待确认")));
  for (const input of ["星砂词甲", "🌌", "<script>", "X OR Y"]) {
    const draft = suggestPubMed(input);
    assert.deepEqual(draft.unresolved, [input]);
    assert.deepEqual(draft.candidates, []);
  }
});

test("empty input and long drafts are never silently shortened", () => {
  for (const value of ["", " \n ", null, 5]) {
    assert.deepEqual(suggestPubMed(value), {concepts: [], candidates: [], unresolved: []});
  }
  const long = "Z".repeat(301);
  const [first] = suggestPubMed(long).candidates;
  assert.equal(first.query, long);
  assert.match(first.reason, /300/);
});

test("plain script works without browser APIs, storage, network or module globals", () => {
  const code = fs.readFileSync(require.resolve("../guest_suggest.js"), "utf8");
  const topic = "FMT 与焦虑";
  const expected = suggestPubMed(topic);
  const context = vm.createContext({topic});
  const value = vm.runInContext(code + "\nJSON.stringify(suggestPubMed(topic))", context);
  assert.deepEqual(JSON.parse(value), expected);
  assert.deepEqual(Object.keys(context).sort(), ["suggestPubMed", "topic"]);
  expected.concepts[0].terms.pop();
  assert.deepEqual(suggestPubMed(topic), JSON.parse(value));
});

test("retain ambiguous acronyms and whole hyphenated identifiers", () => {
  for (const word of ["IS", "ON", "X-ON-7", "X-IS-5"]) {
    const draft = suggestPubMed(word + " 与高血压");
    assert.deepEqual(draft.unresolved, [word]);
    assert.equal(draft.candidates[0].query, word + " AND hypertension");
  }
  assert.equal(suggestPubMed("Is sleep related to memory?").concepts[0].source, "sleep");
});

test("flag the whole negated design without requiring it in either candidate", () => {
  for (const design of ["非随机对照试验", "排除 RCT", "not randomized controlled trial", "non-RCT"]) {
    const draft = suggestPubMed(design + "与睡眠质量");
    assert.deepEqual(draft.unresolved, [design]);
    assert.deepEqual(draft.candidates.map(c => c.query), ['"sleep quality"', "sleep"]);
  }
  assert.deepEqual(suggestPubMed("非随机对照试验").candidates, []);
});
