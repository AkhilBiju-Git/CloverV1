// Fetches logos for Clover's 24 supported stores and eco brands into frontend/logos/.
// Run with Node 18+: node frontend/fetch-logos.mjs
import { mkdir, readdir, unlink, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const OUT_DIR = path.join(__dirname, "logos");

const DOMAINS = [
  "amazon.in", "flipkart.com", "nykaa.com", "myntra.com",
  "beminimalist.co", "dotandkey.com", "plumgoodness.com", "juicychemistry.com",
  "mcaffeine.com", "mamaearth.in", "soultree.in", "vilvahstore.com",
  "earthrhythm.com", "rusticart.in", "khadinatural.com", "biotique.com",
  "letsbeco.com", "barenecessities.in", "brownliving.in", "thebetterhome.com",
  "borngood.in", "koparoclean.com", "phool.co", "nonasties.in",
];

// Direct wordmark sources for storefronts whose HTML hides or embeds CSS sprites.
const DIRECT_WORDMARKS = {
  "amazon.in": "https://upload.wikimedia.org/wikipedia/commons/a/a9/Amazon_logo.svg",
  "flipkart.com": "https://static-assets-web.flixcart.com/batman-returns/batman-returns/p/images/fkheaderlogo_exploreplus-44005d.svg",
  "nykaa.com": "https://cdn.worldvectorlogo.com/logos/nykaa-1.svg",
  "myntra.com": "https://cdn.worldvectorlogo.com/logos/myntra-1.svg",
};

const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36";

function extFromType(contentType = "", url = "") {
  const ct = contentType.toLowerCase();
  if (ct.includes("svg") || /\.svg(?:$|\?)/i.test(url)) return ".svg";
  if (ct.includes("png")) return ".png";
  if (ct.includes("webp")) return ".webp";
  if (ct.includes("jpeg") || ct.includes("jpg")) return ".jpg";
  if (ct.includes("icon") || ct.includes("x-icon")) return ".ico";
  const m = url.split("?")[0].match(/\.(svg|png|webp|jpe?g|ico)$/i);
  return m ? (m[1].toLowerCase() === "jpeg" ? ".jpg" : `.${m[1].toLowerCase()}`) : ".png";
}

function boostShopifyUrl(url) {
  if (!url.includes("/cdn/shop/") && !url.includes("cdn.shopify.com")) return url;
  return url
    .replace(/([?&])(width|height)=\d+/gi, "$1$2=400")
    .replace(/crop=center&?/gi, "")
    .replace(/[?&]$/, "");
}

function extractCandidates(html, baseUrl) {
  const scored = [];
  const resolve = (u) => {
    try { return new URL(u.replace(/&amp;/g, "&"), baseUrl).href; } catch { return null; }
  };

  for (const tag of html.match(/<img\b[^>]*>/gi) || []) {
    if (!/(logo|brand|header__heading)/i.test(tag)) continue;
    const src = tag.match(/\b(?:src|data-src)=["']([^"']+)["']/i)?.[1];
    const r = src && !src.startsWith("data:") && resolve(src);
    if (r) {
      scored.push([300, boostShopifyUrl(r)]);
      scored.push([260, r]);
    }
  }
  for (const m of html.match(/https?:?\/\/[^"'\s<>]*logo[^"'\s<>]*\.(?:svg|png|webp|jpg)/gi) || []) {
    const r = resolve(m);
    if (r) scored.push([240, boostShopifyUrl(r)]);
  }
  for (const tag of html.match(/<link\b[^>]*>/gi) || []) {
    const rel = (tag.match(/\brel=["']([^"']+)["']/i)?.[1] || "").toLowerCase();
    if (!/(apple-touch-icon|icon|shortcut icon)/i.test(rel)) continue;
    const href = tag.match(/\bhref=["']([^"']+)["']/i)?.[1];
    const r = href && !href.startsWith("data:") && resolve(href);
    if (r) scored.push([rel.includes("apple-touch-icon") ? 180 : 60, boostShopifyUrl(r)]);
  }

  scored.sort((a, b) => b[0] - a[0]);
  return [...new Set(scored.map(([, u]) => u))];
}

async function fetchBinary(url) {
  const res = await fetch(url, { headers: { "User-Agent": UA }, signal: AbortSignal.timeout(10000) });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const ct = res.headers.get("content-type") || "";
  if (!ct.includes("image") && !ct.includes("svg") && !ct.includes("octet-stream")) {
    throw new Error(`Not image: ${ct}`);
  }
  const buf = Buffer.from(await res.arrayBuffer());
  if (buf.length < 200) throw new Error("Too small");
  return { buf, ext: extFromType(ct, res.url) };
}

async function clearDomainFiles(domain) {
  for (const file of await readdir(OUT_DIR)) {
    if (file.startsWith(`${domain}.`)) {
      await unlink(path.join(OUT_DIR, file));
    }
  }
}

async function fetchBrandLogo(domain) {
  const candidates = [];
  if (DIRECT_WORDMARKS[domain]) candidates.push(DIRECT_WORDMARKS[domain]);

  for (const origin of [`https://www.${domain}`, `https://${domain}`]) {
    try {
      const res = await fetch(origin, { headers: { "User-Agent": UA }, signal: AbortSignal.timeout(10000) });
      if (res.ok) {
        candidates.push(...extractCandidates(await res.text(), res.url));
        break;
      }
    } catch {}
  }
  candidates.push(`https://www.google.com/s2/favicons?domain=${domain}&sz=128`);

  for (const url of candidates.slice(0, 10)) {
    try {
      const { buf, ext } = await fetchBinary(url);
      if (ext === ".ico") continue;
      await clearDomainFiles(domain);
      const fname = `${domain}${ext}`;
      await writeFile(path.join(OUT_DIR, fname), buf);
      return { domain, file: fname, bytes: buf.length };
    } catch {}
  }
  return { domain, file: null };
}

await mkdir(OUT_DIR, { recursive: true });
const results = await Promise.all(DOMAINS.map(fetchBrandLogo));
console.log(JSON.stringify(results, null, 2));
