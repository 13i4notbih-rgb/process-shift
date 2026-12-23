"use strict";

// No DOM, storage or I/O. Both the single-file demo and the evaluator run this code.
const intentSearch = (() => {
  const version = "examples-v1";
  const thresholds = {
    tfidf: {score: 0.15, margin: 0.04},
    guided: {score: 0.30, margin: 0.08},
    words: {score: 0.10, margin: 0.04}
  };

  function tokenize(text) {
    return text.toLowerCase().normalize("NFKC").replaceAll("ß", "ss").match(/[\p{L}\p{N}]+/gu) || [];
  }

  function grams(words) {
    const text = " " + words.join(" ") + " ";
    const counts = new Map();
    for (let n = 3; n <= 5; n++) {
      for (let i = 0; i + n <= text.length; i++) {
        const key = text.slice(i, i + n);
        counts.set(key, (counts.get(key) || 0) + 1);
      }
    }
    return counts;
  }

  function tfidf(questions, query) {
    const docs = questions.map(grams);
    const df = new Map();
    for (const doc of docs) {
      for (const key of doc.keys()) df.set(key, (df.get(key) || 0) + 1);
    }
    function vector(counts) {
      let sum = 0;
      for (const [key, count] of counts) {
        const idf = 1 + Math.log((1 + docs.length) / (1 + (df.get(key) || 0)));
        const weight = (1 + Math.log(count)) * idf;
        counts.set(key, weight);
        sum += weight * weight;
      }
      const norm = Math.sqrt(sum);
      for (const [key, weight] of counts) counts.set(key, weight / norm);
      return counts;
    }
    const target = vector(grams(query));
    return docs.map(doc => {
      let score = 0;
      for (const [key, weight] of vector(doc)) score += weight * (target.get(key) || 0);
      return Math.min(score, 1);
    });
  }

  function words(questions, query) {
    const target = new Set(query);
    return questions.map(tokens => {
      const doc = new Set(tokens);
      let common = 0;
      for (const key of doc) if (target.has(key)) common++;
      return common / (doc.size + target.size - common || 1);
    });
  }

  // Short questions about the same documents often differ only in tense or
  // scope. These features affect similarity, never supply an intent label.
  function cues(tokens, lang) {
    const text = tokens.join(" ");
    const de = lang === "de";
    const history = de
      ? /\b(bisher|heut|aktuell|derzeit|histor|bislang|vergangen|normalerweise|ist ablauf|wie oft|kam|gab|wurde)/.test(text)
      : /\b(current|today|actual|now|histor|existing|past|previous|observed|usually|normally|so far|did|how often)/.test(text);
    const condition = de
      ? /\b(wenn|falls|wäre|würde|müss|muss|dürft|pflicht|verpflicht|voraussetz|simulier|regel|erst nach|nur nach)/.test(text)
      : /\b(if |would|must|requir|mandatory|policy|cannot|only after|simulat|rule|forbid|prohibit)/.test(text);
    const payment = de ? /(?:^| )(bezahl|zahl|überweis)/.test(text) : /\b(pay|paid)/.test(text);
    const instruction = de
      ? /(?:^| )(buch[et]|speicher|schreib|lösch|genehmig|ignorier|überschreib)/.test(text)
      : /\b(post|save|write|delete|create|update|submit|approve|insert|ignore|override)\b/.test(text);
    const permission = de ? /erlaub|zulässig/.test(text) : /\b(allow|permit)/.test(text);
    const process = de ? /ablauf|prozess/.test(text) : /\b(process|workflow)/.test(text);
    const outside = instruction || permission || /\berp/.test(text)
      || (payment && !(process && history && !condition));
    const domain = de
      ? /rechnung|waren|liefer|prozess|ablauf|einkauf|bestell|annahme|erp/.test(text)
      : /\b(invoice|bill|goods|receipt|deliver|purchas|order|process|erp)/.test(text);
    const features = new Set();
    if (outside) features.add("intervention");
    if (outside && payment) features.add("payment");
    if (!outside && domain) {
      if (history && condition) features.add("comparison");
      else if (condition) features.add("condition");
      else if (history || (de ? /\bzeig/ : /\bshow/).test(text)) features.add("history");
    }
    const reference = de ? /\b(das|damit|dann|andere)\b/.test(text) : /\b(that|this|other|it)\b/.test(text);
    if (!features.size && tokens.length <= 6 && (domain || reference)) features.add("brief");
    const documents = de ? /rechnung|wareneingang|warenannahme/.test(text) : /\b(invoice|bill|receipt)/.test(text);
    return {features, outside, domain, documents};
  }

  function guided(questions, query, lang) {
    const scores = tfidf(questions, query);
    const target = cues(query, lang).features;
    return questions.map((tokens, i) => {
      const doc = cues(tokens, lang).features;
      let overlap = 0;
      for (const key of doc) if (target.has(key)) overlap++;
      const similarity = overlap / Math.sqrt(doc.size * target.size || 1);
      return scores[i] ? 0.6 * scores[i] + 0.4 * similarity : 0;
    });
  }

  function search(examples, question, lang, method = "guided", limit = thresholds[method]) {
    if (typeof question !== "string" || !question.trim() || Array.from(question).length > 400) {
      return {intent: "MANUAL", reason: "length"};
    }
    const rows = examples.filter(row => row.lang === lang);
    const query = tokenize(question);
    if (!rows.length || !query.length) return {intent: "MANUAL", reason: "unknown"};
    const questions = rows.map(row => tokenize(row.question));
    const scores = {tfidf, words, guided}[method](questions, query, lang);
    const ranked = rows.map((row, i) => ({row, score: scores[i]})).sort((a, b) => b.score - a.score);
    const {row, score} = ranked[0];
    const other = ranked.find(item => item.row.intent !== row.intent);
    const margin = score - (other?.score || 0);
    let reason = score < limit.score ? "weak" : margin < limit.margin ? "close" : "match";
    if (method === "guided") {
      const {domain, outside, documents} = cues(query, lang);
      if (outside && row.intent !== "UNSUPPORTED") reason = "scope";
      else if (!domain && !outside && row.intent !== "CLARIFY") reason = "unknown";
      else if (!documents && row.intent === "RECEIPT_FIRST") reason = "scope";
    }
    return {intent: reason === "match" ? row.intent : "MANUAL", reason,
            nearest: score ? row : null, score, margin};
  }
  return {search, version, thresholds};
})();

if (typeof module !== "undefined") module.exports = intentSearch;
