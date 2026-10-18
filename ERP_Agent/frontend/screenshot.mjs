/**
 * 截图脚本 —— 重拍 3C 元器件业务域截图
 *
 * 覆盖场景：
 *   01 欢迎页（能力卡片）
 *   02 Planning 规划阶段
 *   03 Executing 执行阶段 + TodoList
 *   04 工具调用详情
 *   05 Result 结果报告
 *   06 替代料推荐（新增，核心能力）
 *   07 库存预警
 *   08 HITL 审批
 *
 * 用法：
 *   node screenshot.mjs            # 全部
 *   node screenshot.mjs 01 02      # 只拍指定
 */
import { chromium } from "playwright";
import fs from "fs";
import path from "path";

const BASE = "http://127.0.0.1:3000";
const OUT = path.resolve("../docs/screenshots");
const ONLY = process.argv.slice(2);

fs.mkdirSync(OUT, { recursive: true });

const W = 1440;
const H = 900;

function want(id) {
  return ONLY.length === 0 || ONLY.includes(id);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/**
 * 定位主对话输入框。
 *
 * ⚠️ 不能用 page.locator("textarea, input[type='text']").first()
 *    —— 侧边栏的"搜索对话"输入框排在 DOM 前面，会选中它，
 *    结果文字填进搜索框、按 Enter 什么都不会发生。
 *    主输入框的特征是 placeholder 含"输入消息"。
 */
function chatInput(page) {
  return page.locator("textarea[placeholder*='输入消息'], input[placeholder*='输入消息']").first();
}

async function sendMessage(page, text) {
  const input = chatInput(page);
  await input.waitFor({ state: "visible", timeout: 10000 });
  await input.fill(text);
  await sleep(300);
  await input.press("Enter");
}

async function main() {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({
    viewport: { width: W, height: H },
    deviceScaleFactor: 2,
    locale: "zh-CN",
  });
  const page = await ctx.newPage();

  const shot = async (name) => {
    const p = path.join(OUT, name);
    await page.screenshot({ path: p, fullPage: false });
    const size = fs.statSync(p).size;
    console.log(`  OK  ${name}  (${(size / 1024).toFixed(0)} KB)`);
  };

  // ---------- 01 欢迎页 ----------
  if (want("01")) {
    console.log("[01] 欢迎页");
    await page.goto(BASE, { waitUntil: "networkidle" });
    await sleep(1500);
    await shot("01-welcome.png");
  }

  // ---------- 发送一条查询，等规划阶段 ----------
  const askAndCapture = async (query, prefix) => {
    console.log(`\n[${prefix}] 提问: ${query}`);
    await page.goto(BASE, { waitUntil: "networkidle" });
    await sleep(800);

    await sendMessage(page, query);

    // 等首 token / 阶段条出现
    await sleep(2500);

    if (want(prefix + "a")) await shot(`${prefix}a-planning.png`);

    // 等更久让执行推进
    await sleep(12000);
    if (want(prefix + "b")) await shot(`${prefix}b-executing.png`);

    // 等最终结果
    await sleep(25000);
    if (want(prefix + "c")) await shot(`${prefix}c-result.png`);
  };

  // ---------- 02-05 查询场景 ----------
  if (want("02") || want("03") || want("04") || want("05")) {
    await askAndCapture("查一下当前有哪些 EOL 停产物料", "02-05");
  }

  // ---------- 06 替代料推荐（核心） ----------
  if (want("06")) {
    console.log("\n[06] 替代料推荐");
    await page.goto(BASE, { waitUntil: "networkidle" });
    await sleep(800);

    // 卡片是 <button>，要用 button 角色定位。
    // 之前用 getByText 点到的是卡片内 <span> 文本，
    // 点击不触发 onClick，页面停在欢迎页。
    const card = page.getByRole("button", { name: /替代料推荐/ }).first();
    if (await card.count()) {
      console.log("    点击「替代料推荐」卡片");
      await card.click();
      await sleep(2000);
    } else {
      console.log("    卡片未找到，直接输入");
      await sendMessage(page, "GRM188R71C104KA01D 停产了，有什么能顶上的？");
    }

    // 等 Agent 完成替代料分析（这条链路最重：part_query + alt_search + alt_verify）
    await sleep(90000);
    await shot("06-alternative-recommend.png");
  }

  // ---------- 07 库存预警 ----------
  if (want("07")) {
    console.log("\n[07] 库存预警");
    await page.goto(BASE, { waitUntil: "networkidle" });
    await sleep(800);
    await sendMessage(page, "现在有多少物料低于安全库存？列前 10 个");
    await sleep(30000);
    await shot("07-inventory-warning.png");
  }

  // ---------- 08 HITL 审批 ----------
  if (want("08")) {
    console.log("\n[08] HITL 审批");
    await page.goto(BASE, { waitUntil: "networkidle" });
    await sleep(800);
    await sendMessage(
      page,
      "创建采购订单，订单号 PO20261214001，买 100 个 AO3401A，单价 0.13"
    );
    await sleep(35000);
    await shot("08-hitl-approval.png");
  }

  await browser.close();
  console.log(`\n截图输出: ${OUT}`);
}

main().catch((e) => {
  console.error("FAILED:", e.message);
  process.exit(1);
});
