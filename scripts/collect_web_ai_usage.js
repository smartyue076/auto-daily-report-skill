// Node/Playwright 网页端 AI 使用记录采集脚本。
//
// collect_ai_usage.py 在 Python Playwright 不可用或需要兜底时调用本文件。
// 它会复用独立浏览器用户数据目录打开 ChatGPT/豆包/Kimi/DeepSeek 等网页端，
// 等待用户手动登录，按目标日期过滤会话，并把轻量记录以 JSON 输出到 stdout。

const fs = require("fs");
const path = require("path");

function loadPlaywright() {
  // 调用方通过 NODE_PATH/PLAYWRIGHT_NODE_MODULES 控制依赖位置。
  const moduleDir = process.env.PLAYWRIGHT_NODE_MODULES;
  if (moduleDir) {
    return require("playwright");
  }
  return require("playwright");
}

function cleanText(text) {
  return String(text || "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .replace(/[ \t]{2,}/g, " ")
    .trim();
}

function absolutizeUrl(baseUrl, href) {
  if (!href) return baseUrl;
  return href.startsWith("http") ? href : baseUrl.replace(/\/$/, "") + "/" + href.replace(/^\//, "");
}

function makeChat(tool, sourceType, title, content, evidence) {
  return { tool, source_type: sourceType, title, content, evidence };
}

function loginPromptMarkerPath(profileDir) {
  return path.join(profileDir, ".daily_report_login_prompt.json");
}

function recentLoginPromptShouldSkip(profileDir, source) {
  // 避免同一个未登录用户数据目录在短时间内反复弹出登录窗口。
  const cooldownMs = source.login_prompt_cooldown_ms || 12 * 60 * 60 * 1000;
  if (cooldownMs <= 0) return false;
  try {
    const marker = JSON.parse(fs.readFileSync(loginPromptMarkerPath(profileDir), "utf8"));
    return Date.now() - Number(marker.attempted_at || 0) < cooldownMs;
  } catch {
    return false;
  }
}

function markLoginPrompt(profileDir, reason) {
  try {
    fs.mkdirSync(profileDir, { recursive: true });
    fs.writeFileSync(loginPromptMarkerPath(profileDir), JSON.stringify({ attempted_at: Date.now(), reason }, null, 2), "utf8");
  } catch {
  }
}

function clearLoginPrompt(profileDir) {
  try {
    fs.rmSync(loginPromptMarkerPath(profileDir), { force: true });
  } catch {
  }
}

function datePatterns(day) {
  const [year, monthRaw, dateRaw] = String(day || "").split("-");
  const month = Number(monthRaw);
  const date = Number(dateRaw);
  if (!year || !month || !date) return [];
  return [
    `${year}-${String(month).padStart(2, "0")}-${String(date).padStart(2, "0")}`,
    `${year}/${month}/${date}`,
    `${year}/${String(month).padStart(2, "0")}/${String(date).padStart(2, "0")}`,
    `${month}.${date}`,
    `${String(month).padStart(2, "0")}.${String(date).padStart(2, "0")}`,
    `${month}/${date}`,
    `${String(month).padStart(2, "0")}/${String(date).padStart(2, "0")}`,
    `${month}月${date}日`,
  ];
}

function isTodayLabelAllowed(day) {
  const now = new Date();
  const localDay = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  return day === localDay;
}

function isYesterdayLabelAllowed(day) {
  const now = new Date();
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  const localDay = `${yesterday.getFullYear()}-${String(yesterday.getMonth() + 1).padStart(2, "0")}-${String(yesterday.getDate()).padStart(2, "0")}`;
  return day === localDay;
}

function isTargetDay(text, day, historyTargetDay = false) {
  // 网页端历史列表可能只有“今天/昨天”或无日期；这里集中做日期兜底判断。
  const cleaned = cleanText(text);
  if (!cleaned) return false;
  if (datePatterns(day).some((pattern) => cleaned.includes(pattern))) return true;
  const head = cleaned.slice(0, 3000);
  if (isTodayLabelAllowed(day) && /今天|今日|Today/i.test(head)) return true;
  if (isYesterdayLabelAllowed(day) && /昨天|昨日|Yesterday/i.test(head)) return true;
  return Boolean(historyTargetDay);
}

function webHistoryHasDateMarkers(text) {
  const head = cleanText(text).slice(0, 8000);
  if (/今天|今日|昨天|昨日|Today|Yesterday/i.test(head)) return true;
  return [
    /20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?/i,
    /\b\d{1,2}[./月]\d{1,2}日?\b/i,
    /\b\d{1,2}\s*(分钟前|小时前|天前)\b/i,
    /\b(上周|本周|上个月|本月|近\s*\d+\s*天)\b/i,
  ].some((pattern) => pattern.test(head));
}

function mayKeepUndated(source) {
  return Boolean(source.keep_undated_when_logged_in);
}

function relativeSectionLabels(day) {
  if (isTodayLabelAllowed(day)) return { start: /^(今天|今日|Today)$/i, stop: /^(昨天|昨日|Yesterday|7\s*天内|30\s*天内|\d{4}[-年]\d{1,2}|202\d-\d{2})/i };
  if (isYesterdayLabelAllowed(day)) return { start: /^(昨天|昨日|Yesterday)$/i, stop: /^(今天|今日|Today|7\s*天内|30\s*天内|\d{4}[-年]\d{1,2}|202\d-\d{2})/i };
  return null;
}

function targetSectionTitles(text, day) {
  const labels = relativeSectionLabels(day);
  if (!labels) return new Set();
  const titles = [];
  let inSection = false;
  for (const rawLine of cleanText(text).split("\n")) {
    const line = rawLine.trim();
    if (!line) continue;
    if (labels.start.test(line)) {
      inSection = true;
      continue;
    }
    if (inSection && labels.stop.test(line)) break;
    if (inSection && !/^(开启新对话|新对话)$/.test(line)) titles.push(line);
  }
  return new Set(titles);
}

function isUserClosedError(error) {
  return /browser has been closed|context.*closed|page.*closed|target.*closed/i.test(String(error && error.message ? error.message : error));
}

const LOGIN_FORM_SELECTOR = "input[type='password'], input[type='tel'], input[name*='phone'], input[name*='email']";
const LOGIN_ENTRY_SELECTORS = [
  "button:has-text('登录')",
  "a:has-text('登录')",
  "[role='button']:has-text('登录')",
  "button:has-text('Sign in')",
  "a:has-text('Sign in')",
  "[role='button']:has-text('Sign in')",
  "button:has-text('Log in')",
  "a:has-text('Log in')",
  "[role='button']:has-text('Log in')",
  "text=登录",
  "text=Sign in",
  "text=Log in",
];

async function loginEntryVisible(page) {
  for (const selector of LOGIN_ENTRY_SELECTORS) {
    const locator = page.locator(selector).first();
    const count = await locator.count().catch(() => 0);
    if (!count) continue;
    const visible = await locator.isVisible({ timeout: 1000 }).catch(() => false);
    if (visible) return true;
  }
  return false;
}

async function openLoginPanelIfNeeded(page, source) {
  const body = cleanText(await page.locator("body").innerText({ timeout: 3000 }).catch(() => ""));
  const hasLoginForm = await page.locator(LOGIN_FORM_SELECTOR).count().catch(() => 0);
  const hasLoginPromptWords = /手机号|验证码|手机验证码|密码/i.test(body);
  if (hasLoginForm > 0 || hasLoginPromptWords) return false;
  if (!/登录|Sign in|Log in/i.test(body)) return false;

  for (const selector of LOGIN_ENTRY_SELECTORS) {
    const locator = page.locator(selector).first();
    const count = await locator.count().catch(() => 0);
    if (!count) continue;
    const visible = await locator.isVisible({ timeout: 1000 }).catch(() => false);
    if (!visible) continue;
    try {
      await locator.click({ timeout: 3000 });
      await page.waitForTimeout(source.login_panel_wait_ms || 2500);
      return true;
    } catch {
    }
  }
  return false;
}

async function pageMayNeedLogin(page) {
  const url = String(page.url() || "").toLowerCase();
  if (/login|sign_in|signin|auth\/error|passport/.test(url)) return true;
  const text = cleanText(await page.locator("body").innerText().catch(() => "")).slice(0, 2000);
  const hasLoginWords = /手机号|验证码|登录|sign in|log in/i.test(text);
  const hasLoginForm = await page.locator(LOGIN_FORM_SELECTOR).count().catch(() => 0);
  return (hasLoginWords && hasLoginForm > 0) || await loginEntryVisible(page);
}

async function waitForManualLogin(page, source) {
  // 登录等待期间不刷新页面，只轮询 DOM；用户关闭窗口则视为跳过该来源。
  const loginWaitMs = source.login_wait_ms || 600000;
  const loginPollMs = source.login_poll_ms || 30000;
  const started = Date.now();
  await openLoginPanelIfNeeded(page, source);
  while (Date.now() - started < loginWaitMs) {
    await page.waitForTimeout(Math.min(loginPollMs, loginWaitMs - (Date.now() - started)));
    if (page.isClosed()) return "skipped";
    const closedText = cleanText(await page.locator("body").innerText().catch((error) => {
      if (isUserClosedError(error)) return "__USER_CLOSED__";
      return "";
    }));
    if (closedText === "__USER_CLOSED__") return "skipped";
    if (!(await pageMayNeedLogin(page))) {
      await page.waitForTimeout(source.wait_ms || 3500);
      return "logged_in";
    }
    await openLoginPanelIfNeeded(page, source);
  }
  return "timeout";
}

async function collectSidebarLinks(page, maxChats) {
  const selectors = [
    "a[href^='/c/']",
    "a[href*='/c/']",
    "a[href*='/chat/']",
    "a[href*='chat']",
    "a[href*='conversation']",
    "[data-testid*='conversation'] a",
    "[class*='conversation'] a",
    "[class*='history'] a",
    "[role='listitem'] a",
    "aside a",
    "nav a",
  ];
  const items = [];
  const seen = new Set();
  for (const selector of selectors) {
    const links = page.locator(selector);
    const count = await links.count().catch(() => 0);
    for (let index = 0; index < Math.min(count, maxChats * 3); index += 1) {
      const link = links.nth(index);
      const href = await link.getAttribute("href").catch(() => "");
      const text = cleanText(await link.innerText().catch(() => ""));
      const key = `${href}|${text}`;
      if (!href || seen.has(key)) continue;
      seen.add(key);
      items.push({ href, text });
      if (items.length >= maxChats) return items;
    }
  }
  return items;
}

async function collectCurrentPageChat(page, tool, source, settings) {
  const title = cleanText(await page.title().catch(() => "")) || source.display_name || tool;
  const text = await extractChatText(page);
  if (!text || text.length < 100) return null;
  return makeChat(
    source.display_name || tool,
    "web",
    title,
    text.slice(0, settings.max_chars_per_record || 6000),
    page.url()
  );
}

async function extractChatText(page) {
  for (const selector of ["main", "[class*=chat]", "[class*=conversation]", "body"]) {
    const locator = page.locator(selector).first();
    const count = await locator.count().catch(() => 0);
    if (!count) continue;
    const text = cleanText(await locator.innerText().catch(() => ""));
    if (text.length > 100) return text;
  }
  return cleanText(await page.locator("body").innerText().catch(() => ""));
}

async function safeGoto(page, url, options) {
  try {
    await page.goto(url, options);
    return true;
  } catch (error) {
    const message = String(error && error.message ? error.message : error);
    if (/net::ERR_ABORTED|net::ERR_TIMED_OUT|Timeout .* exceeded|frame was detached|Navigation failed because page was closed/i.test(message)) {
      await page.waitForTimeout(2500).catch(() => {});
      return false;
    }
    throw error;
  }
}

async function main() {
  // 入口保持只读采集：不点击发送、不修改网页端内容，只打开历史会话读取可见文本。
  const request = JSON.parse(fs.readFileSync(0, "utf8"));
  const { tool_key: toolKey, source, settings, headless, day } = request;
  const { chromium } = loadPlaywright();
  const profileDir = source.profile_dir || path.join(process.cwd(), "browser_profiles", toolKey);
  if (!headless && recentLoginPromptShouldSkip(profileDir, source)) {
    console.log(JSON.stringify([]));
    return;
  }
  const context = await chromium.launchPersistentContext(profileDir, {
    headless: Boolean(headless),
    viewport: { width: 1440, height: 1000 },
    args: ["--no-sandbox"],
  });
  const chats = [];
  try {
    const page = await context.newPage();
    await safeGoto(page, source.url, { waitUntil: "domcontentloaded", timeout: source.nav_timeout_ms || 20000 });
    await page.waitForTimeout(source.wait_ms || 3500);
    if (await pageMayNeedLogin(page)) {
      if (headless) {
        console.log(JSON.stringify([]));
        return;
      }
      const loginState = await waitForManualLogin(page, source);
      if (loginState === "skipped") {
        markLoginPrompt(profileDir, "user_skipped");
        console.log(JSON.stringify([]));
        return;
      }
      if (loginState !== "logged_in") {
        markLoginPrompt(profileDir, loginState);
        console.log(JSON.stringify([]));
        return;
      }
      clearLoginPrompt(profileDir);
    }
    const landingText = await extractChatText(page);
    const targetTitles = targetSectionTitles(landingText, day);
    let links = await collectSidebarLinks(page, source.max_chats || settings.max_web_chats || 20);
    let undatedHistoryFallback = false;
    if (targetTitles.size) {
      links = links.filter((item) => targetTitles.has(item.text));
    } else if (links.length && !webHistoryHasDateMarkers([landingText.slice(0, 4000), ...links.map((item) => item.text || "")].join("\n"))) {
      const fallbackCount = Number(source.undated_history_fallback_chats || settings.undated_history_fallback_chats || 3);
      links = links.slice(0, Math.max(0, fallbackCount));
      undatedHistoryFallback = true;
    }
    if (!links.length) {
      const currentChat = await collectCurrentPageChat(page, toolKey, source, settings);
      if (currentChat && (isTargetDay(`${currentChat.title}\n${currentChat.content}`, day, source.profile_history_target_day) || (mayKeepUndated(source) && targetTitles.size))) {
        chats.push(currentChat);
      }
      console.log(JSON.stringify(chats));
      return;
    }
    for (let index = 0; index < links.length; index += 1) {
      const item = links[index];
      const url = absolutizeUrl(source.base_url || source.url || "", item.href);
      try {
        await safeGoto(page, url, { waitUntil: "domcontentloaded", timeout: source.nav_timeout_ms || 20000 });
        await page.waitForTimeout(source.chat_wait_ms || 2500);
        const text = await extractChatText(page);
        const matchedTargetTitle = targetTitles.has(item.text);
        if (text && (undatedHistoryFallback || isTargetDay(`${item.text}\n${text.slice(0, 3000)}`, day, source.profile_history_target_day) || matchedTargetTitle)) {
          const content = matchedTargetTitle && mayKeepUndated(source)
            ? `DeepSeek 网页端目标日期会话标题：${item.text}\n\n页面可见内容：\n${text.slice(0, settings.max_chars_per_record || 6000)}`
            : text.slice(0, settings.max_chars_per_record || 6000);
          chats.push(makeChat(source.display_name || toolKey, "web", item.text || `会话 ${index + 1}`, content, page.url()));
        }
      } catch (error) {
        if (isUserClosedError(error)) {
          console.log(JSON.stringify(chats));
          return;
        }
        chats.push(makeChat(source.display_name || toolKey, "web", item.text || `会话 ${index + 1}`, `采集失败：${error.message}`, url));
      }
    }
    console.log(JSON.stringify(chats));
  } finally {
    await context.close();
  }
}

main().catch((error) => {
  if (isUserClosedError(error)) {
    console.log(JSON.stringify([]));
    process.exit(0);
  }
  console.error(error && error.stack ? error.stack : String(error));
  process.exit(1);
});
