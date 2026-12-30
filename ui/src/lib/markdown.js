/** Markdown rendering for tickets, discussions and knowledge. */
import MarkdownIt from "markdown-it";
import { linkifyTicketRefs } from "./board.js";

const SAFE_URL = /^(https?:\/\/|\/|#)/i;

const md = new MarkdownIt({
  // html:true alleen om de whitelist hieronder (`beton_html_whitelist`) te
  // laten beslissen: elk html-token wordt daar óf een kale details/summary-tag
  // óf platte (ge-escapete) tekst. Er komt nooit andere markup door (BETON-458).
  html: true,
  linkify: true,
  breaks: false,
  typographer: false,
});

// Alleen URL's met een expliciet http(s)-schema linkificeren (BETON-406).
// linkify-it's fuzzy-matching herkent standaard ook kale domeinen
// (`www.example.com`) en e-mailadressen zónder schema; die normaliseert
// linkify-it zelf al naar een `http://`/`mailto:`-URL vóórdat onze
// `validateLink`-whitelist hem ziet, dus de whitelist filtert ze niet
// vanzelf weg (mailto: zou dat wel doen — dat schema staat er niet op — maar
// linkify-it's fuzzy `www.`-links krijgen intern al een `http://`-prefix en
// halen de whitelist dus gewoon). Bewuste keuze: alleen wat de gebruiker
// zelf als een volledige URL schreef wordt klikbaar; een los domein of
// e-mailadres in lopende tekst blijft platte tekst.
md.linkify.set({ fuzzyLink: false, fuzzyEmail: false, fuzzyIP: false });

// Whitelist op link- en image-URLs: alleen http(s)://, absoluut pad of anker.
// markdown-it weigert `javascript:` zelf al, maar géén `data:` of vreemde
// schema's — deze regel maakt de policy expliciet en uniform met voorheen.
const _origValidateLink = md.validateLink;
md.validateLink = (url) => SAFE_URL.test(url.trim()) && _origValidateLink(url);

// Open links in een nieuw tabblad met `noopener` (gelijk aan board.js-vóór
// BETON-132). Loopt via een render-rule, dus geldt voor álle varianten.
const _defaultLinkOpen =
  md.renderer.rules.link_open ||
  ((tokens, idx, opts, env, self) => self.renderToken(tokens, idx, opts));
md.renderer.rules.link_open = function (tokens, idx, opts, env, self) {
  if (tokens[idx].attrIndex("target") < 0) tokens[idx].attrPush(["target", "_blank"]);
  if (tokens[idx].attrIndex("rel") < 0) tokens[idx].attrPush(["rel", "noopener noreferrer"]);
  // Markeer autolinks (BETON-406, kale URL via linkify) zodat
  // linkifyTicketRefs hun zichtbare tekst — de URL zelf — met rust laat.
  if (tokens[idx].markup === "linkify" && tokens[idx].attrIndex("data-autolink") < 0) {
    tokens[idx].attrPush(["data-autolink", "1"]);
  }
  return _defaultLinkOpen(tokens, idx, opts, env, self);
};

// <details>/<summary> whitelist (BETON-458). Alleen de kale tags (en
// `<details open>`) komen door, zonder attributen; al het andere HTML-token
// wordt tekst en dus ge-escaped. Draait op de token-stream, dus code-spans en
// codeblokken (geen html-tokens) blijven altijd tekst.
const ALLOWED_TAG = /^<(\/?)(details|summary)(\s+open)?\s*>$/i;
const TAG_SPLIT = /(<\/?(?:details|summary)(?:\s+open)?\s*>)/gi;

function normalizeTag(raw) {
  const m = ALLOWED_TAG.exec(raw);
  if (!m) return null;
  const tag = m[2].toLowerCase();
  if (m[1]) return `</${tag}>`;
  return m[3] && tag === "details" ? "<details open>" : `<${tag}>`;
}

// Een html-blok mag alleen BEGINNEN met een toegestane tag. Alles wat daar niet
// mee begint (<div>, <script>, <!-- -->, <pre> …) blijft zoals vóór html:true
// gewoon een alinea met ge-escapete tekst: het kan een lopende alinea niet meer
// onderbreken en slokt geen lege regels meer op.
const _rule = md.block.ruler.__rules__[md.block.ruler.__find__("html_block")];
const _origHtmlBlock = { fn: _rule.fn, alt: _rule.alt.slice() };
const BLOCK_START = /^<\/?(?:details|summary)(?:\s+open)?\s*>/i;
md.block.ruler.at(
  "html_block",
  (state, startLine, endLine, silent) => {
    const pos = state.bMarks[startLine] + state.tShift[startLine];
    const line = state.src.slice(pos, state.eMarks[startLine]);
    if (!BLOCK_START.test(line)) return false;
    return _origHtmlBlock.fn(state, startLine, endLine, silent);
  },
  { alt: _origHtmlBlock.alt }
);

// Escape zoals in tekst, maar laat bestaande entiteiten (&nbsp;) staan: in een
// alinea zouden die ook ontleed zijn. Een entiteit blijft tekst, nooit markup.
function escapeKeepEntities(s) {
  return md.utils
    .escapeHtml(s)
    .replace(/&amp;(#\d{1,7}|#x[0-9a-f]{1,6}|[a-z][a-z0-9]{1,31});/gi, "&$1;");
}

md.core.ruler.push("beton_html_whitelist", (state) => {
  for (const tok of state.tokens) {
    if (tok.type === "html_block") {
      const parts = tok.content.split(TAG_SPLIT);
      tok.content = parts
        .map((p, i) => (i % 2 === 1 ? normalizeTag(p) ?? escapeKeepEntities(p) : escapeKeepEntities(p)))
        .join("");
    } else if (tok.type === "inline" && tok.children) {
      for (const child of tok.children) {
        if (child.type !== "html_inline") continue;
        const norm = normalizeTag(child.content.trim());
        if (norm) child.content = norm;
        else child.type = "text";
      }
    }
  }
});

// Shift headings down two levels to fit the surrounding page hierarchy.
md.core.ruler.push("beton_heading_offset", (state) => {
  const [heading, content] = state.tokens;
  if (state.env.knowledgeTitle && heading?.type === "heading_open" && heading.tag === "h1"
    && content?.children?.every((child) => child.type === "text")
    && content.children.map((child) => child.content).join("").trim() === state.env.knowledgeTitle.trim()) {
    state.tokens.splice(0, 3);
  }
  for (const token of state.tokens) {
    if (token.type === "heading_open" || token.type === "heading_close") {
      const level = Number(token.tag.slice(1));
      token.tag = "h" + Math.min(level + 2, 6);
    }
  }
});

const KNOWLEDGE_REFERENCE = /\[\[([a-z0-9]+(?:-[a-z0-9]+)*)(?:\|([^\]\n]+))?\]\]/iy;

md.inline.ruler.before("link", "knowledge_reference", (state, silent) => {
  if (!state.env.knowledgePages || state.linkLevel || state.src[state.pos] !== "[") return false;
  KNOWLEDGE_REFERENCE.lastIndex = state.pos;
  const match = KNOWLEDGE_REFERENCE.exec(state.src);
  if (!match || KNOWLEDGE_REFERENCE.lastIndex > state.posMax) return false;
  const slug = match[1].toLowerCase();
  const title = state.env.knowledgePages.get(slug);
  if (title === undefined) return false;
  if (!silent) {
    const token = state.push("knowledge_reference", "button", 0);
    token.meta = { slug, label: match[2]?.trim() || title };
  }
  state.pos = KNOWLEDGE_REFERENCE.lastIndex;
  return true;
});

md.renderer.rules.knowledge_reference = (tokens, index) => {
  const { slug, label } = tokens[index].meta;
  return `<button type="button" class="knowledge-reference" data-knowledge-page="${md.utils.escapeHtml(slug)}">${md.utils.escapeHtml(label)}</button>`;
};

/**
 * Vervang `@handle` van bekende users door een gestyleerde mention-chip. Draait
 * op reeds veilige markdown-it-HTML: `@` is letterlijk (geen markup), en de
 * handle matcht alleen `[A-Za-z0-9_-]+`, dus er komt nooit onveilige markup
 * binnen. Alleen bekende handles (case-insensitief) worden een chip;
 * e-mailadressen (`foo@bar`) en pad-fragmenten (`/@x`) blijven met rust.
 * Overgenomen uit board.js (BETON-60), dat sinds BETON-132 geen renderer meer
 * bevat — deze helper is de enige plek waar mentions worden aangebracht.
 *
 * @param {string} html   veilige markdown-it-output-HTML
 * @param {Set<string>} handles  bekende handles (lowercased)
 * @returns {string}
 */
// Nabewerking mag uitsluitend tekst raken, nooit bestaande HTML-attributen.
function textOnly(html, replace) {
  return html.split(/(<[^>]+>)/g).map((part, i) => i % 2 ? part : replace(part)).join("");
}

function _mentions(html, handles) {
  if (!handles || handles.size === 0) return html;
  return textOnly(html, part => part.replace(
    /(^|[^\w@/])@([A-Za-z0-9_-]+)/g,
    (m, pre, handle) =>
      handles.has(handle.toLowerCase())
        ? `${pre}<span class="mention" data-mention="${handle}">@${handle}</span>`
        : m
  ));
}

/**
 * Render markdown voor de **smalle** context (drawer-omschrijving, comments,
 * triage-chat) naar veilige HTML op basis van markdown-it (BETON-132).
 *
 * Heading-offset +2 (`#`→`<h3>` … `###`→`<h5>`, H4–H6 clampen op H6) om de
 * visuele hiërarchie in de smalle kolom te behouden — gelijk aan de oude
 * eigen parser. Ondersteunt volledige GFM-tabellen en H1–H6, die de oude
 * parser niet kon (BETON-132). `@handle`-mentions van bekende users worden
 * chips (BETON-60); ticketrefs van bekende project-keys worden klikbaar
 * (BETON-107).
 *
 * @param {string} text
 * @param {Array<string>|Set<string>} [knownHandles]  handles die als chip renderen
 * @param {Iterable<string>} [knownProjectKeys] bekende project-keys (voor ticketref-links)
 * @returns {string} veilige HTML
 */
export function renderMarkdown(text, knownHandles = [], knownProjectKeys = []) {
  const handles =
    knownHandles instanceof Set
      ? new Set([...knownHandles].map((h) => String(h).toLowerCase()))
      : new Set((knownHandles || []).map((h) => String(h).toLowerCase()));
  let html = md.render(String(text ?? "")).replace(/\n$/, "");
  if (handles.size) html = _mentions(html, handles);
  const keys = new Set([...knownProjectKeys].map((k) => String(k).toUpperCase()));
  if (keys.size) html = linkifyTicketRefs(html, keys);
  return html;
}

export function renderKnowledgeMarkdown(text, title, pages) {
  return md.render(String(text ?? ""), { knowledgeTitle: title, knowledgePages: pages });
}
