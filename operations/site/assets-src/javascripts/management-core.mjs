const JOB_ID_PATTERN = /^[0-9a-f]{32}$/;
const ACTIONS = new Set(["archive", "delete"]);

export function validateConfig(config) {
  if (!config || typeof config !== "object") throw new Error("缺少管理設定");
  const required = [
    "gitlab_base_url", "project_id", "project_path", "target_branch",
    "journal_root", "branch_prefix", "oauth_client_id", "oauth_callback_path",
    "oauth_scope", "minimum_access_level", "site_url", "oauth_redirect_uri",
  ];
  for (const key of required) {
    if (!(key in config)) throw new Error(`管理設定缺少 ${key}`);
  }
  if (config.oauth_scope !== "api") throw new Error("OAuth scope 必須是 api");
  if (config.minimum_access_level?.archive !== 30 || config.minimum_access_level?.delete !== 40) {
    throw new Error("Archive/Delete 權限設定不正確");
  }
  return config;
}

// A code or error that does not match an action started in this tab may come
// from someone else starting an authorization with our client ID.
export function classifyCallback(params, pending, now, ttlMs) {
  const hasOAuthResponse = params.has("code") || params.has("error");
  if (!pending || !params.get("state") || params.get("state") !== pending.state) {
    return { kind: hasOAuthResponse ? "unexpected" : "missing" };
  }
  if (now - Number(pending.createdAt) > ttlMs) return { kind: "expired" };
  if (params.get("error")) {
    return { kind: "denied", message: params.get("error_description") || params.get("error") };
  }
  if (!params.get("code")) return { kind: "missing" };
  return { kind: "authorized", code: params.get("code") };
}

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1"]);

// Production always uses the https redirect URI fixed at build time. A loopback
// host is local testing; its callback sits next to this script's site root.
export function redirectUri(config, location, scriptUrl) {
  if (!LOOPBACK_HOSTS.has(location.hostname)) return config.oauth_redirect_uri;
  const callbackPath = String(config.oauth_callback_path).replace(/^\/+/, "");
  return new URL(`../${callbackPath}`, scriptUrl).href;
}

export function httpsUpgradeUrl(location, siteUrl) {
  const site = new URL(siteUrl);
  if (location.protocol !== "http:" || site.protocol !== "https:" || location.host !== site.host) return null;
  return `https:${location.href.slice("http:".length)}`;
}

export function validateJobId(jobId) {
  if (!JOB_ID_PATTERN.test(jobId || "")) throw new Error("文件 job_id 格式不正確");
  return jobId;
}

export function branchName(config, action, jobId) {
  validateJobId(jobId);
  if (!ACTIONS.has(action)) throw new Error("不支援的管理操作");
  return `${String(config.branch_prefix).replace(/\/$/, "")}/${action}-${jobId.slice(0, 12)}`;
}

export function operationCommitMessage(action, title) {
  if (!ACTIONS.has(action)) throw new Error("不支援的管理操作");
  const normalizedTitle = String(title || "Trano document").replace(/\s+/g, " ").trim();
  return action === "archive"
    ? `docs: archive ${normalizedTitle}`
    : `docs: delete ${normalizedTitle}`;
}

export function validateRecoveryBranch(branch, expectedCommitTitle) {
  if (!branch || branch.commit?.title !== expectedCommitTitle) {
    throw new Error("既有管理分支不是由相同操作建立，請由 Maintainer 檢查");
  }
  return branch;
}

export function validateBundlePath(config, bundlePath, jobId) {
  validateJobId(jobId);
  const root = String(config.journal_root).replace(/^\/+|\/+$/g, "");
  const escapedRoot = root.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const pattern = new RegExp(`^${escapedRoot}/\\d{4}/\\d{2}/[^/]+-${jobId.slice(0, 8)}$`);
  if (!pattern.test(bundlePath || "")) throw new Error("文件 bundle 路徑不在允許範圍");
  return bundlePath;
}

function splitHeader(markdown) {
  if (!markdown.startsWith("---\n")) return null;
  const closing = markdown.indexOf("\n---\n", 4);
  if (closing < 0) return null;
  return { lines: markdown.slice(4, closing).split("\n"), body: markdown.slice(closing + 5) };
}

function joinHeader({ lines, body }) {
  return `---\n${lines.join("\n")}\n---\n${body}`;
}

function lifecycleBlock(lines) {
  const start = lines.findIndex((line) => /^lifecycle:\s*$/.test(line));
  if (start < 0) return null;
  let end = start + 1;
  while (end < lines.length && (/^\s/.test(lines[end]) || !lines[end].trim())) end += 1;
  return { start, end };
}

function withoutLifecycle(markdown) {
  const header = splitHeader(markdown);
  if (!header) return null;
  const block = lifecycleBlock(header.lines);
  if (block) header.lines.splice(block.start, block.end - block.start);
  return joinHeader(header);
}

function yamlScalar(raw) {
  if (raw.startsWith('"')) {
    try {
      return JSON.parse(raw);
    } catch (_) {
      return raw.replace(/^"|"$/g, "");
    }
  }
  return raw.replace(/^'|'$/g, "");
}

export function updateLifecycleFrontMatter(markdown, { archivedAt, archivedBy, reason }) {
  const header = splitHeader(withoutLifecycle(markdown) ?? "");
  if (!header) throw new Error("文件缺少完整的 YAML front matter");
  // Line separators such as U+2028 would break the YAML scalar and the site build.
  header.lines.push(
    "lifecycle:",
    '  status: "archived"',
    `  archived_at: ${yamlString(singleLine(archivedAt))}`,
    `  archived_by: ${yamlString(singleLine(archivedBy))}`,
    `  reason: ${yamlString(singleLine(reason))}`,
  );
  return joinHeader(header);
}

export function lifecycleValue(markdown, key) {
  const header = splitHeader(markdown);
  if (!header) return null;
  const block = lifecycleBlock(header.lines);
  if (!block) return null;
  const escaped = key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const pattern = new RegExp(`^\\s+${escaped}:\\s*(.*?)\\s*$`);
  for (const line of header.lines.slice(block.start + 1, block.end)) {
    const match = line.match(pattern);
    if (match) return yamlScalar(match[1]);
  }
  return null;
}

export function lifecycleStatus(markdown) {
  if (!splitHeader(markdown)) return null;
  return lifecycleValue(markdown, "status") || "active";
}

// A branch or MR with the operation's name may have been prepared by someone
// else. It is reused only when its diff is exactly this operation.
export function validateOperationChange(action, diffs, bundle) {
  const expected = action === "archive" ? [`${bundle.bundlePath}/index.md`] : bundle.files;
  const seen = new Set();
  const matches = diffs.every((diff) => {
    if (diff.old_path !== diff.new_path || diff.renamed_file || seen.has(diff.new_path)) return false;
    seen.add(diff.new_path);
    if (!expected.includes(diff.new_path)) return false;
    return action === "archive" ? !diff.new_file && !diff.deleted_file : Boolean(diff.deleted_file);
  });
  if (!matches || seen.size !== expected.length) {
    throw new Error("既有管理分支的變更不符合這次操作，請由 Maintainer 檢查");
  }
}

export function validateArchivedContent({ original, updated, username }) {
  const sameDocument = withoutLifecycle(original) !== null && withoutLifecycle(original) === withoutLifecycle(updated);
  if (!sameDocument || lifecycleStatus(updated) !== "archived" || lifecycleValue(updated, "archived_by") !== username) {
    throw new Error("既有封存分支的內容不符合這次操作，請由 Maintainer 檢查");
  }
}

export function frontMatterValue(markdown, key) {
  const header = splitHeader(markdown);
  if (!header) return null;
  const escaped = key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = header.lines.join("\n").match(new RegExp(`^${escaped}:\\s*["']?([^"'\\n]+)["']?\\s*$`, "m"));
  return match ? match[1].trim() : null;
}

export function mergeRequestDescription({ action, requester, jobId, documentUrl, reason, files }) {
  const verb = action === "archive" ? "Archive" : "Delete";
  const fileLines = files.map((path) => `- \`${singleLine(path)}\``).join("\n");
  return [
    `Trano ${verb} request.`,
    "",
    `Requester: \`@${singleLine(requester)}\``,
    `Job ID: \`${singleLine(jobId)}\``,
    `Document: ${singleLine(documentUrl)}`,
    `Reason: ${singleLine(reason)}`,
    "",
    "Files:",
    fileLines,
    "",
    action === "delete"
      ? "Delete removes the current bundle from the target branch. Git history and stored blobs are not purged."
      : "Archive keeps the document available by direct URL but removes it from normal indexes and search.",
    "",
    "This Merge Request requires human review and is not automatically merged.",
  ].join("\n");
}

// User input must never start its own line in an MR description, where GitLab
// would execute it as a quick action such as /merge or /approve.
export function singleLine(value) {
  return String(value ?? "").replace(/\s+/g, " ").trim();
}

export function yamlString(value) {
  return JSON.stringify(String(value ?? ""));
}
