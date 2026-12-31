"use strict";

// Local text words only. Keep the dictionary and helpers private to the live bundle.
function suggestPubMed(topic) {
  const concepts = [], candidates = [], unresolved = [];
  const result = {concepts, candidates, unresolved};
  if (typeof topic !== "string" || !topic.trim()) return result;

  // Chinese aliases, English alternatives, optional explanation and broader term.
  const vocabulary = [
    [["粪菌移植", "粪便菌群移植", "肠道菌群移植", "菌群移植"],
      ["fecal microbiota transplantation", "faecal microbiota transplantation", "FMT"],
      "OR 合并美英拼写及缩写，FMT 也可能有其他含义。"],
    [["溃疡性结肠炎"], ["ulcerative colitis"]],
    [["随机对照试验", "随机对照研究", "随机对照实验"],
      ["randomized controlled trial", "randomised controlled trial", "RCT"],
      "按输入限定随机对照试验，OR 合并美英拼写和缩写，可能漏掉未明确描述设计的文章。"],
    [["睡眠时长", "睡眠时间"], ["sleep duration"], "限定睡眠时长。", "sleep"],
    [["睡眠"], ["sleep"]],
    [["工作记忆"], ["working memory"], "限定工作记忆。", "memory"],
    [["记忆力", "记忆"], ["memory"]],
    [["运动", "体育锻炼"], ["exercise"]],
    [["血压"], ["blood pressure"]],
    [["高血压"], ["hypertension"]],
    [["糖尿病"], ["diabetes"]],
    [["焦虑"], ["anxiety"]],
    [["抑郁症", "抑郁"], ["depression"]],
    [["认知功能"], ["cognitive function"]],
    [["睡眠质量"], ["sleep quality"], "限定睡眠质量。", "sleep"],
    [["失眠"], ["insomnia"]],
    [["儿童"], ["children"]],
    [["成年人", "成人"], ["adults"]],
    [["老年人"], ["older adults"]],
  ];
  const aliases = new Map();
  for (const entry of vocabulary) {
    for (const word of [...entry[0], ...entry[1]]) aliases.set(word.toLowerCase(), entry);
  }

  // Match longer aliases first. Never take FMT out of a longer identifier.
  const left = "(?<![a-z0-9_-])", right = "(?![a-z0-9_-])";
  const words = [...aliases.keys()].sort((a, b) => b.length - a.length)
    .map(word => /^[a-z]/.test(word) ? word + right : word);
  const standalone = words.map(word => /^[a-z]/.test(word) ? left + word : word);
  const connectors = [
    "是否|如何|对于|关于|之间|影响|关系|相关性|相关|作用|治疗|疗效|以及|研究|的|对|与|和|及|在",
    left + "(?:what|how|does|effects?|impact|association|relationship|between|and|of|on|in|with|for|to|treats?|treatment|affects?|the|is|are)" + right,
    "[,，。？！?!、:：;；()（）]+|\\.(?=\\s|$)",
  ];
  // Keep a directly negated concept intact for review. Never infer an exclusion.
  // Match whole word families before tokenizing individual aliases or connectors.
  const chineseNegative = [
    "非", "没有", "无", "排除", "剔除", "去除", "除去", "去掉", "删去", "删除", "移除", "忽略", "省略", "避免",
    "不(?:要|需要|是|想要|考虑|采用|使用|接受|进行|包含|包括|纳入|含有?|伴有?|涉及)?",
    "未(?:曾|见|有|采用|使用|接受|进行|包含|包括|纳入|含有?|伴有?|涉及)?"
  ];
  const englishNegative = [
    "no", "non", "without", "except(?: for)?", "exclud(?:e[sd]?|ing)",
    "omit(?:s|ted|ting)?", "exclusion of", "omission of", "lack(?:s|ed|ing| of)?",
    "remov(?:e[sd]?|ing)", "(?:avoid|discard)(?:s|ed|ing)?", "skip(?:s|ped|ping)?",
    "ignor(?:e[sd]?|ing)", "not(?: includ(?:e[sd]?|ing))?", "(?:do|does|did) not include"
  ];
  const negative = "(?:" + chineseNegative.join("|") + "|" + left +
    "(?:" + englishNegative.join("|") + ")(?![a-z0-9_]))";
  const qualified = negative + "\\s*-?\\s*(?<negated>" + words.join("|") + ")";
  const token = new RegExp([qualified, ...standalone, ...connectors].join("|"), "giu");
  const seen = new Set();
  const pending = new Set();
  let broaden;
  function add(source, terms, reason, wider) {
    if (seen.has(terms[0].toLowerCase())) return;
    seen.add(terms[0].toLowerCase());
    if (wider && !broaden) broaden = {index: concepts.length, wider};
    concepts.push({source, terms, reason: reason || "按词表使用英文检索词，请核对含义。"});
  }

  function remainder(fragment) {
    // Keep unlisted English phrases editable, without interpreting query syntax.
    for (const part of fragment.match(/[\p{Script=Han}]+|[^\p{Script=Han}]+/gu) || []) {
      const phrase = part.trim();
      if (!phrase) continue;
      pending.add(phrase);
      if (/^[A-Za-z0-9]+(?:[- ]+[A-Za-z0-9]+)*$/.test(phrase) &&
          /[A-Za-z]/.test(phrase) && !/\b(?:OR|NOT|AND)\b/i.test(phrase)) {
        add(phrase, [phrase], "词表外原词已纳入，请确认分词和缩写，未扩展同义词。");
      }
    }
  }

  const input = topic.trim().replace(/\s+/gu, " ");
  // A parenthesized abbreviation or an earlier synonym can refer to the same
  // negated concept. Leave conflicting mentions for review in either order.
  const negated = new Set();
  for (const {groups} of input.matchAll(token)) {
    if (groups.negated) negated.add(aliases.get(groups.negated.toLowerCase()));
  }
  let offset = 0;
  for (const match of input.matchAll(token)) {
    remainder(input.slice(offset, match.index));
    const source = match[0];
    const entry = aliases.get(source.toLowerCase());
    if (match.groups.negated || negated.has(entry)) {
      pending.add(source);
    } else if (entry) {
      const [, terms, reason, wider] = entry;
      add(source, terms.map(t => t.toLowerCase() === source.toLowerCase() ? source : t), reason, wider);
    } else if (/^[A-Z]{2,}$/.test(source) && source !== "AND") {
      // An uppercase connector can be a domain acronym, e.g. IS.
      remainder(source);
    }
    offset = match.index + source.length;
  }
  remainder(input.slice(offset));
  unresolved.push(...pending);
  if (!concepts.length) {
    if (!unresolved.length) unresolved.push(input);
    return result;
  }

  function group(terms, suffix = "") {
    const parts = terms.map(t => (t.includes(" ") ? '"' + t + '"' : t) + suffix);
    return parts.length === 1 ? parts[0] : "(" + parts.join(" OR ") + ")";
  }
  const groups = concepts.map(c => group(c.terms));
  const caution = unresolved.length ? "请核对待确认词，未列入概念的内容未加入检索。" : "";
  function offer(kind, query, reason) {
    candidates.push({kind, query, reason: reason + caution +
      (Array.from(query).length > 300 ? "超过 300 字，请编辑缩短。" : "")});
  }
  offer("recommended", groups.join(" AND "), (groups.length > 1 ?
    "用 AND 要求各概念同时出现，不限定它们之间的关系。" : "按识别出的概念检索。") +
    "带引号的短语可能漏掉其他表述。");
  // A broader synonym must not bring a negated concept back into the query.
  if (broaden && !negated.has(aliases.get(broaden.wider))) {
    const {index, wider} = broaden;
    groups[index] = wider;
    offer("broader", [...new Set(groups)].join(" AND "),
      "将“" + concepts[index].source + "”放宽为 " + wider + "，可能增加无关结果。");
  } else {
    groups[0] = group(concepts[0].terms, "[Title]");
    offer("narrower", groups.join(" AND "),
      "要求“" + concepts[0].source + "”对应词出现在标题中，可能漏掉仅在摘要中提到的文章。");
  }
  return result;
}

// Validate both paths before exposing any server text in the editor.
const decodeSuggestion = data => {
  const {state, concepts, candidates, unresolved} = data;
  const text = value => typeof value === "string" && value.trim().length > 0;
  const strings = values => Array.isArray(values) && values.every(text);
  const invalid = () => { throw new Error("invalid suggestion"); };
  if (!strings(unresolved) || !Array.isArray(candidates) || !Array.isArray(concepts) ||
      !concepts.every(c => text(c.source) && strings(c.terms) && text(c.reason) &&
        ["core", "optional", "excluded", "uncertain"].includes(c.role))) invalid();
  if (state === "clarify") {
    if (candidates.length || !unresolved.length) invalid();
    return {state, concepts, candidates, unresolved};
  }
  if (state !== "ready" || !concepts.length || candidates.length < 2 || candidates.length > 3 ||
      !candidates.every(c => ["recommended", "broader", "narrower"].includes(c.kind) &&
        text(c.reason) && text(c.query) && [...c.query].length <= 300 &&
        !/[\x00-\x1f\x7f]/.test(c.query)) ||
      !candidates.some(c => c.kind === "recommended") ||
      new Set(candidates.map(c => c.kind)).size !== candidates.length ||
      new Set(candidates.map(c => c.query.trim().toLowerCase())).size !== candidates.length) invalid();
  return {state, concepts, candidates, unresolved};
};

if (typeof module !== "undefined" && module.exports) module.exports = {suggestPubMed, decodeSuggestion};
