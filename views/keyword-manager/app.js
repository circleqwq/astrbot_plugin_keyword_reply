const $ = id => document.getElementById(id);
const bools = ["enabled", "ignore_case", "stop_propagation", "debug_log"];
const selects = ["match_mode", "reply_target"];
let previous = null;
let rules = [];
let dirty = false;
let busy = false;
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;

function status(message, error = false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}
function changed() {
  dirty = true;
  status("有尚未保存的修改");
}
function setBusy(value) {
  busy = value;
  $("save").disabled = value || !previous;
  $("reload").disabled = value;
}
function splitRule(raw) {
  const match = /==>|=>|＝>|＝＞|->|－>|→/.exec(raw);
  if (!match || raw.trimStart().startsWith("#")) return null;
  return {key: raw.slice(0, match.index), sep: match[0],
    reply: raw.slice(match.index + match[0].length)};
}
function renderRules() {
  const root = $("rules");
  root.replaceChildren();
  const query = $("search").value.trim().toLocaleLowerCase();
  $("count").textContent = "(" + rules.length + ")";
  rules.forEach((raw, index) => {
    if (query && !raw.toLocaleLowerCase().includes(query)) return;
    const card = document.createElement("div");
    card.className = "rule";
    const head = document.createElement("div");
    head.className = "rule-head";
    const title = document.createElement("span");
    const parts = splitRule(raw);
    title.textContent = "规则 " + (index + 1) + (parts ? "" : " · 原始行");
    const remove = document.createElement("button");
    remove.textContent = "移除";
    remove.onclick = () => { rules.splice(index, 1); changed(); renderRules(); };
    head.append(title, remove);
    card.append(head);
    if (parts) {
      for (const field of ["key", "reply"]) {
        const label = document.createElement("label");
        label.append(field === "key" ? "触发词" : "回复内容（用 \\n 换行）");
        const input = document.createElement(field === "key" ? "input" : "textarea");
        input.value = parts[field];
        input.addEventListener("input", () => {
          parts[field] = input.value;
          rules[index] = parts.key + parts.sep + parts.reply;
          changed();
        });
        label.append(input);
        card.append(label);
      }
    } else {
      const label = document.createElement("label");
      label.append("原始规则或注释");
      const input = document.createElement("textarea");
      input.value = raw;
      input.oninput = () => { rules[index] = input.value; changed(); };
      input.onchange = renderRules;
      label.append(input);
      card.append(label);
    }
    root.append(card);
  });
}
function collect() {
  const settings = {...previous, rules: [...rules]};
  for (const key of bools) settings[key] = $(key).checked;
  for (const key of selects) settings[key] = $(key).value;
  const seconds = Number($("cooldown").value);
  if (!$("cooldown").value || !Number.isSafeInteger(seconds) || seconds < 0)
    throw new Error("冷却时间必须是非负整数");
  settings.cooldown = seconds;
  return settings;
}
function display(settings) {
  previous = settings;
  rules = Array.isArray(settings.rules) ? settings.rules.map(String)
    : typeof settings.rules === "string" ? settings.rules.split(/\r?\n/) : [];
  for (const key of bools) $(key).checked = settings[key];
  for (const key of selects) $(key).value = settings[key];
  $("cooldown").value = settings.cooldown;
  $("search").value = "";
  dirty = false;
  renderRules();
}
async function load() {
  setBusy(true);
  try {
    if (!bridge) throw new Error("请从 AstrBot 插件页面打开此面板");
    await bridge.ready();
    const data = await bridge.apiGet("rules");
    display(data.settings);
    status("配置已加载");
  } catch (e) { status("加载失败：" + e.message, true); }
  finally { setBusy(false); }
}
$("reload").onclick = () => {
  if (!dirty || confirm("重新加载会丢弃未保存的修改，继续吗？")) load();
};
$("save").onclick = async () => {
  if (busy || !previous) return;
  try {
    const settings = collect();
    setBusy(true);
    const data = await bridge.apiPost("settings", {settings, previous});
    display(data.settings);
    status("配置已保存");
  } catch (e) { status("保存失败：" + e.message, true); }
  finally { setBusy(false); }
};
$("preview").onclick = async () => {
  try {
    const settings = collect();
    if (settings.match_mode === "regex") throw new Error("正则模式不提供在线测试");
    const data = await bridge.apiPost("preview", {settings, text: $("sample").value});
    $("result").textContent = data.matched ? "匹配成功\n" + data.reply : "未匹配";
  } catch (e) { $("result").textContent = "测试失败：" + e.message; }
};
$("add").onclick = () => {
  rules.push("新关键词=>回复内容");
  $("search").value = "";
  changed();
  renderRules();
};
$("search").oninput = renderRules;
for (const key of [...bools, ...selects, "cooldown"]) $(key).onchange = changed;
window.addEventListener("beforeunload", event => {
  if (dirty) { event.preventDefault(); event.returnValue = ""; }
});
load();
