import {
  branchName,
  classifyCallback,
  frontMatterValue,
  httpsUpgradeUrl,
  lifecycleStatus,
  mergeRequestDescription,
  operationCommitMessage,
  redirectUri,
  updateLifecycleFrontMatter,
  validateArchivedContent,
  validateBundlePath,
  validateConfig,
  validateJobId,
  validateOperationChange,
  validateRecoveryBranch,
} from "./management-core.mjs";

const STORAGE_KEY = "operations-journal-pending-action";
const PENDING_TTL_MS = 10 * 60 * 1000;
const config = validateConfig(window.OPERATIONS_JOURNAL_MANAGEMENT || {});

function apiRoot() {
  return `${String(config.gitlab_base_url).replace(/\/$/, "")}/api/v4`;
}

function callbackUrl() {
  return redirectUri(config, window.location, import.meta.url);
}

function randomUrlSafe(bytes = 32) {
  const values = new Uint8Array(bytes);
  crypto.getRandomValues(values);
  return base64Url(values);
}

function base64Url(bytes) {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function codeChallenge(verifier) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}

function encodeUtf8Base64(value) {
  const bytes = new TextEncoder().encode(value);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

function decodeUtf8Base64(value) {
  const binary = atob(value.replace(/\s/g, ""));
  return new TextDecoder().decode(Uint8Array.from(binary, (character) => character.charCodeAt(0)));
}

async function gitlab(path, token, options = {}) {
  const response = await fetch(`${apiRoot()}${path}`, {
    ...options,
    headers: {
      Accept: "application/json",
      Authorization: `Bearer ${token}`,
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
  });
  if (response.status === 404 && options.allow404) return null;
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const payload = await response.json();
      message = payload.message ? JSON.stringify(payload.message) : JSON.stringify(payload);
    } catch (_) {
      // Keep the HTTP status when GitLab did not return JSON.
    }
    throw new Error(`GitLab API 失敗：${message}`);
  }
  if (response.status === 204) return null;
  return { data: await response.json(), response };
}

async function paginatedTree(path, token, ref = config.target_branch) {
  const entries = [];
  let page = "1";
  do {
    const query = new URLSearchParams({
      path,
      ref,
      recursive: "true",
      per_page: "100",
      page,
    });
    const result = await gitlab(`/projects/${config.project_id}/repository/tree?${query}`, token);
    entries.push(...result.data);
    page = result.response.headers.get("X-Next-Page") || "";
  } while (page);
  return entries;
}

async function repositoryFile(path, token, ref = config.target_branch) {
  const query = new URLSearchParams({ ref });
  const result = await gitlab(
    `/projects/${config.project_id}/repository/files/${encodeURIComponent(path)}?${query}`,
    token,
  );
  return { ...result.data, text: decodeUtf8Base64(result.data.content) };
}

async function resolveBundle(jobId, token, ref) {
  validateJobId(jobId);
  const entries = await paginatedTree(config.journal_root, token, ref);
  const suffix = `-${jobId.slice(0, 8)}/metadata.json`;
  const candidates = entries.filter((entry) => entry.type === "blob" && entry.path.endsWith(suffix));
  for (const candidate of candidates) {
    const metadataFile = await repositoryFile(candidate.path, token, ref);
    const metadata = JSON.parse(metadataFile.text);
    if (metadata.job_id !== jobId) continue;
    const bundlePath = candidate.path.slice(0, -"/metadata.json".length);
    validateBundlePath(config, bundlePath, jobId);
    const bundleEntries = await paginatedTree(bundlePath, token, ref);
    const files = bundleEntries.filter((entry) => entry.type === "blob").map((entry) => entry.path).sort();
    for (const required of ["index.md", "metadata.json", "source.md"]) {
      if (!files.includes(`${bundlePath}/${required}`)) throw new Error(`文件 bundle 缺少 ${required}`);
    }
    return { bundlePath, files };
  }
  throw new Error("在 master 找不到對應的文件 bundle");
}

async function currentUserAndAccess(token, action) {
  const user = (await gitlab("/user", token)).data;
  const membership = await gitlab(
    `/projects/${config.project_id}/members/all/${user.id}`,
    token,
    { allow404: true },
  );
  const minimum = Number(config.minimum_access_level[action]);
  if (!membership || Number(membership.data.access_level) < minimum) {
    throw new Error(action === "delete" ? "Delete 僅允許 Maintainer" : "你沒有 Archive 權限");
  }
  return user;
}

async function openMergeRequest(sourceBranch, token) {
  const query = new URLSearchParams({
    state: "opened",
    source_branch: sourceBranch,
    target_branch: config.target_branch,
    per_page: "1",
  });
  const result = await gitlab(`/projects/${config.project_id}/merge_requests?${query}`, token);
  return result.data[0] || null;
}

async function createMergeRequest({ action, pending, user, token, sourceBranch, files }) {
  const title = operationCommitMessage(action, pending.title);
  const description = mergeRequestDescription({
    action,
    requester: user.username,
    jobId: pending.jobId,
    documentUrl: pending.documentUrl,
    reason: pending.reason,
    files,
  });
  const result = await gitlab(`/projects/${config.project_id}/merge_requests`, token, {
    method: "POST",
    body: JSON.stringify({
      source_branch: sourceBranch,
      target_branch: config.target_branch,
      title,
      description,
      remove_source_branch: true,
    }),
  });
  return result.data;
}

// Anyone with Developer access can push a branch or open an MR with this
// operation's name, so reuse requires the exact expected change. Otherwise the
// requester's identity could carry someone else's commits into master.
async function verifyReusableChange({ action, sourceBranch, startSha, bundle, user, token }) {
  const query = new URLSearchParams({ from: startSha, to: sourceBranch, straight: "false" });
  const comparison = await gitlab(`/projects/${config.project_id}/repository/compare?${query}`, token);
  validateOperationChange(action, comparison.data.diffs || [], bundle);
  if (action === "archive") {
    const indexPath = `${bundle.bundlePath}/index.md`;
    const [original, updated] = await Promise.all([
      repositoryFile(indexPath, token, startSha),
      repositoryFile(indexPath, token, sourceBranch),
    ]);
    validateArchivedContent({ original: original.text, updated: updated.text, username: user.username });
  }
}

async function performAction(pending, token) {
  const action = pending.action;
  const user = await currentUserAndAccess(token, action);
  const sourceBranch = branchName(config, action, pending.jobId);
  const commitMessage = operationCommitMessage(action, pending.title);

  // Pin every read and the eventual commit to one immutable target revision.
  // This prevents a concurrent master update from changing the delete set.
  const target = await gitlab(
    `/projects/${config.project_id}/repository/branches/${encodeURIComponent(config.target_branch)}`,
    token,
  );
  const startSha = target.data.commit.id;
  const bundle = await resolveBundle(pending.jobId, token, startSha);
  const reuse = { action, sourceBranch, startSha, bundle, user, token };

  const existing = await openMergeRequest(sourceBranch, token);
  if (existing) {
    if (existing.author?.id !== user.id) {
      throw new Error(`已有其他人建立的同名 Merge Request，請由 Maintainer 檢查：${existing.web_url}`);
    }
    await verifyReusableChange(reuse);
    return existing;
  }
  const existingBranch = await gitlab(
    `/projects/${config.project_id}/repository/branches/${encodeURIComponent(sourceBranch)}`,
    token,
    { allow404: true },
  );
  if (existingBranch) {
    validateRecoveryBranch(existingBranch.data, commitMessage);
    await verifyReusableChange(reuse);
    return createMergeRequest({ action, pending, user, token, sourceBranch, files: bundle.files });
  }
  let actions;
  if (action === "archive") {
    const indexPath = `${bundle.bundlePath}/index.md`;
    const indexFile = await repositoryFile(indexPath, token, startSha);
    if (frontMatterValue(indexFile.text, "job_id") !== pending.jobId) {
      throw new Error("文件 front matter 的 job_id 不符合");
    }
    if (lifecycleStatus(indexFile.text) === "archived") {
      throw new Error("文件已經是 archived 狀態");
    }
    const updated = updateLifecycleFrontMatter(indexFile.text, {
      archivedAt: new Date().toISOString(),
      archivedBy: user.username,
      reason: pending.reason,
    });
    actions = [{
      action: "update",
      file_path: indexPath,
      content: encodeUtf8Base64(updated),
      encoding: "base64",
      last_commit_id: indexFile.last_commit_id,
    }];
  } else {
    actions = bundle.files.map((filePath) => ({ action: "delete", file_path: filePath }));
  }

  await gitlab(`/projects/${config.project_id}/repository/commits`, token, {
    method: "POST",
    body: JSON.stringify({
      branch: sourceBranch,
      start_sha: startSha,
      commit_message: commitMessage,
      actions,
    }),
  });
  return createMergeRequest({ action, pending, user, token, sourceBranch, files: bundle.files });
}

async function beginAuthorization(action, document) {
  if (!config.enabled || !config.oauth_client_id) throw new Error("管理功能尚未設定 OAuth Application ID");
  const reason = await confirmAction(action, document.dataset.documentTitle || "這篇文件");
  if (!reason) return;
  const state = randomUrlSafe();
  const verifier = randomUrlSafe(48);
  const pending = {
    action,
    jobId: validateJobId(document.dataset.jobId),
    title: document.dataset.documentTitle || "Trano document",
    reason,
    documentUrl: window.location.href.split("#")[0],
    returnUrl: window.location.href,
    state,
    verifier,
    createdAt: Date.now(),
  };
  sessionStorage.setItem(STORAGE_KEY, JSON.stringify(pending));
  const authorize = new URL("/oauth/authorize", config.gitlab_base_url);
  authorize.search = new URLSearchParams({
    client_id: config.oauth_client_id,
    redirect_uri: callbackUrl(),
    response_type: "code",
    scope: config.oauth_scope,
    state,
    code_challenge: await codeChallenge(verifier),
    code_challenge_method: "S256",
  }).toString();
  window.location.assign(authorize.href);
}

function confirmAction(action, title) {
  return new Promise((resolve) => {
    const dialog = document.createElement("dialog");
    dialog.className = "knowledge-management-dialog";
    const form = document.createElement("form");
    form.method = "dialog";
    const heading = document.createElement("h2");
    heading.textContent = action === "archive" ? "封存文件" : "刪除文件";
    const description = document.createElement("p");
    description.textContent = action === "archive"
      ? `${title} 將退出一般索引與搜尋，但直接 URL 仍可閱讀。`
      : `${title} 的完整 bundle 將由 MR 移除；Git history 與既有 blob 不會被 purge。`;
    const label = document.createElement("label");
    const reasonHeading = document.createElement("span");
    reasonHeading.className = "knowledge-management-dialog__label";
    reasonHeading.textContent = "原因";
    const reasonRequired = document.createElement("span");
    reasonRequired.className = "knowledge-required-badge";
    reasonRequired.textContent = "必填";
    reasonHeading.append(reasonRequired);
    const textarea = document.createElement("textarea");
    textarea.rows = 4;
    textarea.placeholder = "說明為什麼要執行這個操作";
    textarea.setAttribute("aria-required", "true");
    label.append(reasonHeading, textarea);
    const deleteLabel = document.createElement("label");
    const deleteHeading = document.createElement("span");
    deleteHeading.className = "knowledge-management-dialog__label";
    deleteHeading.textContent = "輸入 DELETE 確認";
    const deleteRequired = document.createElement("span");
    deleteRequired.className = "knowledge-required-badge";
    deleteRequired.textContent = "必填";
    deleteHeading.append(deleteRequired);
    const deleteInput = document.createElement("input");
    if (action === "delete") {
      deleteInput.placeholder = "DELETE";
      deleteInput.autocomplete = "off";
      deleteInput.setAttribute("aria-required", "true");
      deleteLabel.append(deleteHeading, deleteInput);
    }
    const buttons = document.createElement("div");
    buttons.className = "knowledge-management-dialog__actions";
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.textContent = "取消";
    const submit = document.createElement("button");
    submit.type = "submit";
    submit.textContent = action === "archive" ? "建立封存 MR" : "建立刪除 MR";
    submit.className = action === "delete"
      ? "knowledge-manage-button knowledge-manage-button--danger"
      : "knowledge-manage-button";
    submit.disabled = true;
    buttons.append(cancel, submit);
    form.append(heading, description, label);
    if (action === "delete") form.append(deleteLabel);
    form.append(buttons);
    dialog.append(form);
    document.body.append(dialog);
    cancel.addEventListener("click", () => dialog.close("cancel"));
    const updateSubmitState = () => {
      const reasonValid = Boolean(textarea.value.trim());
      const confirmationValid = action !== "delete" || deleteInput.value === "DELETE";
      submit.disabled = !(reasonValid && confirmationValid);
      submit.dataset.help = submit.disabled
        ? (reasonValid ? "請完整輸入 DELETE（大寫）" : "請先填寫原因")
        : (action === "archive" ? "授權後建立封存分支與 MR" : "授權後建立刪除分支與 MR");
    };
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (submit.disabled) return;
      dialog.close("confirm");
    });
    textarea.addEventListener("input", updateSubmitState);
    if (action === "delete") deleteInput.addEventListener("input", updateSubmitState);
    dialog.addEventListener("close", () => {
      const result = dialog.returnValue === "confirm" ? textarea.value.trim() : null;
      dialog.remove();
      resolve(result || null);
    }, { once: true });
    updateSubmitState();
    dialog.showModal();
    textarea.focus();
  });
}

async function exchangeCode(code, verifier) {
  const response = await fetch(new URL("/oauth/token", config.gitlab_base_url), {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      client_id: config.oauth_client_id,
      code,
      redirect_uri: callbackUrl(),
      code_verifier: verifier,
    }),
  });
  if (!response.ok) throw new Error(`OAuth token 交換失敗：${response.status}`);
  const payload = await response.json();
  if (!payload.access_token) throw new Error("OAuth 回應沒有 access_token");
  return payload.access_token;
}

async function revokeToken(token) {
  try {
    await fetch(new URL("/oauth/revoke", config.gitlab_base_url), {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ client_id: config.oauth_client_id, token }),
    });
  } catch (_) {
    // The token is still kept only in memory and is discarded on navigation.
  }
}

function setCallbackStatus(message, isError = false) {
  const status = document.getElementById("journal-management-status");
  if (!status) return;
  status.textContent = message;
  status.setAttribute("role", isError ? "alert" : "status");
  status.classList.toggle("knowledge-management-status--error", isError);
}

function showUnexpectedAuthorization() {
  const status = document.getElementById("journal-management-status");
  const warning = document.createElement("p");
  warning.textContent = "收到一個不是由這個分頁發起的 GitLab 授權。如果你剛才沒有按下「封存文件」或「刪除文件」，可能有人試圖取得你的 GitLab 權限。";
  const action = document.createElement("p");
  const link = document.createElement("a");
  link.href = new URL("/-/user_settings/applications", config.gitlab_base_url).href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.textContent = "立即到 GitLab 撤銷 Trano 的授權";
  action.append(link, "，並通知專案 Maintainer。");
  const note = document.createElement("p");
  note.textContent = "如果你剛才確實有按下按鈕，可能是重複開啟了授權頁，回到文件頁重新操作即可。";
  status.replaceChildren(warning, action, note);
  status.setAttribute("role", "alert");
  status.classList.add("knowledge-management-status--error");
}

function takePendingAction() {
  const raw = sessionStorage.getItem(STORAGE_KEY);
  sessionStorage.removeItem(STORAGE_KEY);
  try {
    return raw ? JSON.parse(raw) : null;
  } catch (_) {
    return null;
  }
}

async function handleCallback() {
  const status = document.getElementById("journal-management-status");
  if (!status) return false;
  const params = new URLSearchParams(window.location.search);
  // Remove the one-time code from the address bar and history immediately.
  window.history.replaceState(null, "", window.location.pathname);
  const pending = takePendingAction();
  const result = classifyCallback(params, pending, Date.now(), PENDING_TTL_MS);
  if (result.kind === "unexpected") {
    showUnexpectedAuthorization();
    return true;
  }
  if (result.kind !== "authorized") {
    const messages = {
      missing: "找不到待處理的管理操作，請回到文件頁重新開始。",
      expired: "管理操作已逾時，請回到文件頁重新開始。",
      denied: `GitLab 授權未完成：${result.message}`,
    };
    setCallbackStatus(messages[result.kind], true);
    return true;
  }
  let token = null;
  try {
    setCallbackStatus("正在交換短效授權並檢查 GitLab 權限…");
    token = await exchangeCode(result.code, pending.verifier);
    setCallbackStatus("正在驗證文件 bundle 並建立 Merge Request…");
    const mergeRequest = await performAction(pending, token);
    setCallbackStatus("Merge Request 已建立，正在前往 GitLab…");
    await revokeToken(token);
    token = null;
    window.location.replace(mergeRequest.web_url);
  } catch (error) {
    if (token) await revokeToken(token);
    setCallbackStatus(error instanceof Error ? error.message : String(error), true);
  }
  return true;
}

function initializeDocumentActions() {
  for (const link of document.querySelectorAll("[data-journal-feedback]")) {
    link.href = link.href.replace(encodeURIComponent("{{PAGE_URL}}"), encodeURIComponent(window.location.href.split("#")[0]));
  }
  for (const container of document.querySelectorAll("[data-journal-document]")) {
    for (const button of container.querySelectorAll("[data-journal-action]")) {
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          await beginAuthorization(button.dataset.journalAction, container);
        } catch (error) {
          window.alert(error instanceof Error ? error.message : String(error));
        } finally {
          button.disabled = false;
        }
      });
    }
  }
}

async function main() {
  // Pages also serves plain http; OAuth needs a secure context and the https callback.
  const secureUrl = httpsUpgradeUrl(window.location, config.site_url);
  if (secureUrl) {
    window.location.replace(secureUrl);
    return;
  }
  if (await handleCallback()) return;
  initializeDocumentActions();
}

main().catch((error) => setCallbackStatus(error instanceof Error ? error.message : String(error), true));
