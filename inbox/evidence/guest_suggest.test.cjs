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

test("keep direct negatives together and out of every search and explanation", () => {
  for (const [topic, pending, expected] of [
    ["睡眠质量研究，不要RCT", "不要RCT", ['"sleep quality"', "sleep"]],
    ["sleep quality, no RCT", "no RCT", ['"sleep quality"', "sleep"]],
    ["无糖尿病的成年人睡眠质量", "无糖尿病", ['adults AND "sleep quality"', "adults AND sleep"]],
    ["失眠与不运动", "不运动", ["insomnia", "insomnia[Title]"]],
    ["adults with no diabetes", "no diabetes", ["adults", "adults[Title]"]],
    ["儿童与没有高血压", "没有高血压", ["children", "children[Title]"]]
  ]) {
    const draft = suggestPubMed(topic);
    assert.deepEqual(draft.unresolved, [pending], topic);
    assert.deepEqual(draft.candidates.map(c => c.query), expected, topic);
    assert.doesNotMatch(JSON.stringify(draft.concepts), /RCT|diabetes|exercise|hypertension|随机对照/);
  }
  assert.deepEqual(suggestPubMed("工作记忆，不要记忆").candidates.map(c => c.kind),
    ["recommended", "narrower"]);
  assert.deepEqual(suggestPubMed("不要RCT").candidates, []);
  assert.match(suggestPubMed("sleep quality and RCT").candidates[0].query, / AND .* OR RCT\)$/);
  assert.equal(suggestPubMed("糖尿病的成年人睡眠质量").candidates[0].query,
    'diabetes AND adults AND "sleep quality"');
  assert.equal(suggestPubMed("NANO 与运动").candidates[0].query, "NANO AND exercise");
});

test("a repeated alias cannot reintroduce a negated design", () => {
  for (const topic of ["不要随机对照试验（RCT）的睡眠质量研究", "RCT and sleep quality, no randomized controlled trial"]) {
    const draft = suggestPubMed(topic);
    assert.deepEqual(draft.candidates.map(c => c.query), ['"sleep quality"', "sleep"]);
    assert.ok(draft.unresolved.includes("RCT"));
    assert.equal(draft.unresolved.length, 2);
  }
});

test("direct negation families preserve the entire phrase across known concepts", () => {
  const prefixes = [
    "非", "排除", "不要", "不包括", "不包含", "不含", "不是", "不纳入", "不需要", "不伴有",
    "不伴", "不", "没有", "无", "no ", "not ", "without ", "excluding ", "non-",
    "exclude ", "excludes ", "excluded ", "omit ", "omits ", "omitting ", "omitted ",
    "未", "剔除", "未曾", "未见", "未纳入", "去除", "不考虑", "避免", "EXCLUDE ", "do not include "
  ];
  for (const word of ["RCT", "FMT", "运动", "糖尿病", "失眠", "血压", "焦虑", "认知功能",
    "老年人", "儿童", "抑郁症", "高血压"]) {
    const positive = suggestPubMed("睡眠质量，" + word);
    assert.equal(positive.concepts[1].source, word);
    assert.deepEqual(positive.unresolved, []);
    assert.ok(positive.candidates.every(c => c.query.includes(positive.concepts[1].terms[0])));
    for (const prefix of prefixes) {
      const phrase = prefix + word;
      const draft = suggestPubMed("睡眠质量，" + phrase);
      assert.deepEqual(draft.unresolved, [phrase], phrase);
      assert.deepEqual(draft.concepts, [positive.concepts[0]], phrase);
      assert.deepEqual(draft.candidates.map(c => c.query), ['"sleep quality"', "sleep"], phrase);
    }
  }
});

test("negated aliases take precedence in both orders and block conflicting broadening", () => {
  for (const phrase of ["剔除RCT", "exclude RCT", "omitting RCT"]) {
    for (const parts of [[phrase, "随机对照试验"], ["随机对照试验", phrase]]) {
      const draft = suggestPubMed(["失眠", ...parts].join("，"));
      assert.deepEqual(draft.unresolved, parts);
      assert.deepEqual(draft.candidates.map(c => c.query), ["insomnia", "insomnia[Title]"]);
    }
  }
  assert.deepEqual(suggestPubMed("working memory, exclude memory").candidates.map(c => c.query),
    ['"working memory"', '"working memory"[Title]']);
  assert.deepEqual(suggestPubMed("X-OMIT-7 与运动").candidates[0].query, "X-OMIT-7 AND exercise");
});

test("agent response requires distinct choices or a clarification, never truncates", () => {
  const {decodeSuggestion} = require("../guest_suggest.js");
  const concepts = [{source: "甲", terms: ["alpha"], reason: "原词", role: "core"}];
  const best = {kind: "recommended", query: "😀".repeat(300), reason: "保留原意"};
  const other = {kind: "broader", query: "alpha", reason: "扩大范围"};
  const ready = {state: "ready", candidates: [other, best], unresolved: [], concepts};
  assert.deepEqual(decodeSuggestion(ready), ready);
  const clarify = {state: "clarify", candidates: [], unresolved: ["请补充"], concepts: []};
  assert.deepEqual(decodeSuggestion(clarify), clarify);
  for (const changes of [{state: "unknown"}, {state: "clarify"}, {unresolved: [42]},
    {concepts: [{...concepts[0], role: "unknown"}]}, {concepts: [{...concepts[0], terms: [{}]}]},
    {candidates: [best]}, {candidates: [best, {...other, query: best.query}]},
    {candidates: [other, {...best, query: best.query + "a"}]},
    {candidates: [other, {...best, query: "a\nb"}]}]) {
    assert.throws(() => decodeSuggestion({...ready, ...changes}));
  }
});
