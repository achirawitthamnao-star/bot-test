const $ = (id) => document.getElementById(id);
let csrfToken = "";

async function getCsrf() {
  const response = await fetch("/api/dashboard/csrf", { credentials: "same-origin" });
  if (!response.ok) throw new Error("Dashboard ยังไม่ได้เปิดใช้งาน");
  const data = await response.json();
  csrfToken = data.csrf_token;
}

function showApp() {
  $("loginView").hidden = true;
  $("appView").hidden = false;
}

function showLogin() {
  $("loginView").hidden = false;
  $("appView").hidden = true;
}

async function loadStatus() {
  const response = await fetch("/api/dashboard/status", { credentials: "same-origin" });
  if (response.status === 401) {
    showLogin();
    await getCsrf();
    return;
  }
  if (!response.ok) throw new Error("ไม่สามารถโหลดข้อมูลสถานะได้");
  const data = await response.json();
  $("botStatus").textContent = data.discord_connected ? "Online" : "Offline";
  $("botIdentity").textContent = data.bot_name ? data.bot_name : "Discord bot";
  $("guildCount").textContent = Number(data.guild_count || 0).toLocaleString("th-TH");
  $("memberCount").textContent = Number(data.member_count || 0).toLocaleString("th-TH");
  $("latency").textContent = data.latency_ms == null ? "—" : Math.round(data.latency_ms) + " ms";
  $("uptimeText").textContent = "ทำงานมาแล้ว " + formatDuration(data.uptime_seconds || 0);
  $("gatewayText").textContent = data.discord_connected ? "เชื่อมต่อ Discord Gateway แล้ว" : "ยังไม่ได้เชื่อมต่อ Discord";
  $("gatewayDot").classList.toggle("online", Boolean(data.discord_connected));
  $("connectionPill").textContent = data.discord_connected ? "● Connected" : "● Disconnected";
  $("connectionPill").style.color = data.discord_connected ? "#4dd6a0" : "#ff9aaa";
  $("serverCount").textContent = data.guilds?.length || 0;
  $("serverList").innerHTML = "";
  if (!data.guilds?.length) {
    $("serverList").innerHTML = '<div class="empty">ยังไม่พบเซิร์ฟเวอร์ หรือบอทยังไม่ออนไลน์</div>';
  } else {
    for (const guild of data.guilds) {
      const row = document.createElement("div");
      row.className = "server-item";
      const avatar = document.createElement("div");
      avatar.className = "server-avatar";
      avatar.textContent = (guild.name || "?").trim().charAt(0).toUpperCase();
      const info = document.createElement("div");
      info.className = "server-info";
      const name = document.createElement("b");
      name.textContent = guild.name || "Unknown server";
      const count = document.createElement("small");
      count.textContent = Number(guild.member_count || 0).toLocaleString("th-TH") + " members";
      info.append(name, count);
      row.append(avatar, info);
      $("serverList").append(row);
    }
  }
  $("lastUpdated").textContent = "อัปเดต " + new Date().toLocaleTimeString("th-TH");
}

function formatDuration(total) {
  const seconds = Math.max(0, Math.floor(total));
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return [days ? days + " วัน" : "", hours ? hours + " ชม." : "", minutes + " นาที"].filter(Boolean).join(" ");
}

$("loginForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("loginError").textContent = "";
  try {
    if (!csrfToken) await getCsrf();
    const response = await fetch("/api/dashboard/login", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
      body: JSON.stringify({ password: $("password").value })
    });
    const data = await response.json();
    if (!response.ok) throw new Error(response.status === 429 ? "เข้าสู่ระบบไม่สำเร็จหลายครั้ง กรุณารอสักครู่" : "รหัสผ่านไม่ถูกต้อง");
    csrfToken = data.csrf_token;
    $("password").value = "";
    showApp();
    await loadStatus();
  } catch (error) {
    $("loginError").textContent = error.message;
  }
});

$("logoutBtn").addEventListener("click", async () => {
  await fetch("/api/dashboard/logout", {
    method: "POST",
    credentials: "same-origin",
    headers: { "X-CSRF-Token": csrfToken }
  });
  await getCsrf();
  showLogin();
});

$("refreshBtn").addEventListener("click", async () => {
  try { await loadStatus(); } catch (error) { $("lastUpdated").textContent = error.message; }
});

(async function init() {
  try {
    await getCsrf();
    const response = await fetch("/api/dashboard/status", { credentials: "same-origin" });
    if (response.ok) {
      showApp();
      await loadStatus();
    } else {
      showLogin();
    }
  } catch (error) {
    $("loginError").textContent = error.message;
    showLogin();
  }
})();
