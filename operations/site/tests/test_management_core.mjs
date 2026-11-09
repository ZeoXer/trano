import test from "node:test";
import assert from "node:assert/strict";

import {
  branchName,
  classifyCallback,
  frontMatterValue,
  lifecycleValue,
  httpsUpgradeUrl,
  lifecycleStatus,
  mergeRequestDescription,
  operationCommitMessage,
  redirectUri,
  updateLifecycleFrontMatter,
  validateArchivedContent,
  validateOperationChange,
  validateBundlePath,
  validateRecoveryBranch,
} from "../assets-src/javascripts/management-core.mjs";

const config = {
  journal_root: "operations/journal/documents",
  branch_prefix: "docs/operation-log-management",
};
const jobId = "0123456789abcdef0123456789abcdef";

test("archive updates only lifecycle front matter", () => {
  const source = `---\ntitle: "Example"\njob_id: "${jobId}"\nlifecycle:\n  status: active\n---\n\n## 摘要\n\nKeep me.\n`;
  const updated = updateLifecycleFrontMatter(source, {
    archivedAt: "2026-10-01T00:00:00.000Z",
    archivedBy: "alice",
    reason: "Replaced",
  });
  assert.equal(frontMatterValue(updated, "job_id"), jobId);
  assert.match(updated, /status: "archived"/);
  assert.match(updated, /archived_by: "alice"/);
  assert.match(updated, /## 摘要\n\nKeep me\./);
  assert.equal((updated.match(/^lifecycle:$/gm) || []).length, 1);
});

test("bundle and branch names stay inside the configured scope", () => {
  const path = `operations/journal/documents/2026/10/example-${jobId.slice(0, 8)}`;
  assert.equal(validateBundlePath(config, path, jobId), path);
  assert.equal(
    branchName(config, "delete", jobId),
    "docs/operation-log-management/delete-0123456789ab",
  );
  assert.throws(() => validateBundlePath(config, "operations/journal/documents/../../.git", jobId));
  assert.throws(() => branchName(config, "purge", jobId));
});

test("merge request text makes review and non-purge behavior explicit", () => {
  const description = mergeRequestDescription({
    action: "delete",
    requester: "alice",
    jobId,
    documentUrl: "https://example.test/document/",
    reason: "Duplicate",
    files: ["operations/journal/documents/2026/10/example/index.md"],
  });
  assert.match(description, /requires human review/);
  assert.match(description, /not automatically merged/);
  assert.match(description, /not purged/);
});

test("a branch left after MR failure can be recovered only for the same operation", () => {
  const title = operationCommitMessage("archive", " Example\nDocument ");
  assert.equal(title, "docs: archive Example Document");
  const branch = { commit: { title } };
  assert.equal(validateRecoveryBranch(branch, title), branch);
  assert.throws(
    () => validateRecoveryBranch({ commit: { title: "unrelated change" } }, title),
    /不是由相同操作建立/,
  );
});

test("user input cannot start a quick action line in the MR description", () => {
  const description = mergeRequestDescription({
    action: "archive",
    requester: "alice",
    jobId,
    documentUrl: "https://example.test/document/\n/approve",
    reason: "Outdated\n/merge\n\n/assign_reviewer @me",
    files: ["operations/journal/documents/2026/10/example/index.md"],
  });
  assert.doesNotMatch(description, /^\s*\//m);
  assert.match(description, /Reason: Outdated \/merge \/assign_reviewer @me/);
});

test("lifecycle status is read only from front matter", () => {
  const body = "\n```yaml\nlifecycle:\n  status: archived\n```\n";
  assert.equal(lifecycleStatus(`---\ntitle: "A"\n---\n${body}`), "active");
  assert.equal(lifecycleStatus(`---\ntitle: "A"\nlifecycle:\n  status: "active"\n---\n${body}`), "active");
  assert.equal(lifecycleStatus(`---\nlifecycle:\n  status: archived\ntags: []\n---\n`), "archived");
});

test("callbacks not started in this tab are flagged as unexpected", () => {
  const pending = { state: "abc", createdAt: 1_000 };
  const ttl = 600_000;
  const at = (query, value = pending, now = 2_000) => classifyCallback(new URLSearchParams(query), value, now, ttl);
  assert.deepEqual(at("code=x&state=abc"), { kind: "authorized", code: "x" });
  assert.equal(at("code=x&state=abc", null).kind, "unexpected");
  assert.equal(at("code=x&state=other").kind, "unexpected");
  assert.equal(at("code=x").kind, "unexpected");
  assert.equal(at("error=access_denied&state=other").kind, "unexpected");
  assert.equal(at("", null).kind, "missing");
  assert.equal(at("code=x&state=abc", pending, 1_000 + ttl + 1).kind, "expired");
  assert.deepEqual(at("error=access_denied&state=abc"), { kind: "denied", message: "access_denied" });
});

test("only the configured site is upgraded from http to https", () => {
  const site = "https://pages.example.com/trano/";
  const location = (href) => new URL(href);
  assert.equal(
    httpsUpgradeUrl(location("http://pages.example.com/trano/a/?q=1#h"), site),
    "https://pages.example.com/trano/a/?q=1#h",
  );
  assert.equal(httpsUpgradeUrl(location("https://pages.example.com/x"), site), null);
  assert.equal(httpsUpgradeUrl(location("http://127.0.0.1:8000/"), site), null);
});

test("loopback hosts use a local callback, everything else the fixed https URI", () => {
  const config = {
    oauth_callback_path: "manage/callback/",
    oauth_redirect_uri: "https://pages.example.com/trano/manage/callback/",
  };
  const at = (page, script) => redirectUri(config, new URL(page), script);
  assert.equal(
    at("http://localhost:8765/documents/a/", "http://localhost:8765/javascripts/management.js"),
    "http://localhost:8765/manage/callback/",
  );
  assert.equal(
    at("http://127.0.0.1:8765/", "http://127.0.0.1:8765/javascripts/management.js"),
    "http://127.0.0.1:8765/manage/callback/",
  );
  assert.equal(
    at("http://pages.example.com/trano/", "http://pages.example.com/trano/javascripts/management.js"),
    config.oauth_redirect_uri,
  );
});

test("archive values are written as single-line YAML strings", () => {
  const source = `---\ntitle: "Example"\n---\nBody\n`;
  const updated = updateLifecycleFrontMatter(source, {
    archivedAt: "2026-10-01T00:00:00.000Z",
    archivedBy: "alice",
    reason: "Outdated\u2028/merge\nsecond line",
  });
  assert.doesNotMatch(updated, /\u2028/);
  assert.equal(lifecycleValue(updated, "reason"), "Outdated /merge second line");
  assert.equal(lifecycleValue(updated, "archived_by"), "alice");
});

const bundle = {
  bundlePath: "operations/journal/documents/2026/10/example-01234567",
  files: [
    "operations/journal/documents/2026/10/example-01234567/index.md",
    "operations/journal/documents/2026/10/example-01234567/metadata.json",
    "operations/journal/documents/2026/10/example-01234567/source.md",
  ],
};
const deleted = (path) => ({ old_path: path, new_path: path, deleted_file: true, new_file: false, renamed_file: false });
const modified = (path) => ({ old_path: path, new_path: path, deleted_file: false, new_file: false, renamed_file: false });

test("a reused delete branch must delete exactly the bundle", () => {
  assert.doesNotThrow(() => validateOperationChange("delete", bundle.files.map(deleted), bundle));
  for (const diffs of [
    bundle.files.slice(1).map(deleted),
    [...bundle.files.map(deleted), modified(".gitlab-ci.yml")],
    [...bundle.files.slice(1).map(deleted), modified(bundle.files[0])],
    [...bundle.files.map(deleted), deleted(bundle.files[0])],
  ]) {
    assert.throws(() => validateOperationChange("delete", diffs, bundle), /不符合這次操作/);
  }
});

test("a reused archive branch may only modify the document page", () => {
  const index = `${bundle.bundlePath}/index.md`;
  assert.doesNotThrow(() => validateOperationChange("archive", [modified(index)], bundle));
  for (const diffs of [
    [modified(index), modified("operations/site/assets-src/javascripts/management.js")],
    [deleted(index)],
    [{ ...modified(index), old_path: `${bundle.bundlePath}/source.md`, renamed_file: true }],
    [],
  ]) {
    assert.throws(() => validateOperationChange("archive", diffs, bundle), /不符合這次操作/);
  }
});

test("a reused archive branch must only change the lifecycle block", () => {
  const original = `---\ntitle: "Example"\nlifecycle:\n  status: "active"\ntags: []\n---\n\nBody\n`;
  const archive = (username) => updateLifecycleFrontMatter(original, {
    archivedAt: "2026-10-01T00:00:00.000Z",
    archivedBy: username,
    reason: "Replaced",
  });
  assert.doesNotThrow(() => validateArchivedContent({ original, updated: archive("alice"), username: "alice" }));
  assert.throws(
    () => validateArchivedContent({ original, updated: archive("mallory"), username: "alice" }),
    /不符合這次操作/,
  );
  assert.throws(
    () => validateArchivedContent({ original, updated: archive("alice").replace("Body", "<script>x</script>"), username: "alice" }),
    /不符合這次操作/,
  );
  assert.throws(
    () => validateArchivedContent({ original, updated: original, username: "alice" }),
    /不符合這次操作/,
  );
});
