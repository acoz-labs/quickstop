import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

from test_sdlc_evidence import CI_LOG_REDACTED, CI_SCRATCH, CI_SESSION, CI_SLUG, ci_log

loader = importlib.machinery.SourceFileLoader("release", str(Path(__file__).resolve().parents[1] / "bin/sdlc-release"))
spec = importlib.util.spec_from_loader(loader.name, loader)
r = importlib.util.module_from_spec(spec)
loader.exec_module(r)

# Fixture home paths are joined at runtime so no literal machine path sits in this file
# and public-content scans need no exclusion for it.
HOME = "/" + "home"
# getattr, so these tests also load against main's tool to show which of them fail there.
REAL_HISTORY = getattr(r, "LocalHistory", None)


class UndeclaredHistory:
    """The local history of the fake API's repository, as FakeGitHub fakes its API: declared nowhere.
    Tests of the history itself use REAL_HISTORY on real git fixture repositories."""

    def __init__(self, root):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def commit(self, oid, head=False):
        return "0" * 40, []

    def reachable(self, head):
        return {head}

    def declares(self, oid):
        return False


def setUpModule():
    if REAL_HISTORY is None:
        return
    history = patch.object(r, "LocalHistory", UndeclaredHistory)
    history.start()
    unittest.addModuleCleanup(history.stop)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.artifact = "sha256:" + "b" * 64
        self.config = {"acceptance": ["bin/accept"], "delivery_profile": "service"}
        self.impl = [{"number": 2, "head": "c" * 40, "merge": self.sha, "author": "Builder"}]
        self.candidate = {"repo": "o/r", "issue": 1, "sha": self.sha, "artifact": self.artifact,
                          "implementation": self.impl, "spec_sha256": r.e.sha256(b"Specification"),
                          "config_sha256": r.e.sha256(r.e.encoded(self.config))}

    def gate(self, actor="Reviewer", subject=None, candidate=None):
        with patch.object(r.e, "identity"), patch.object(r, "release_route", return_value=None), patch.object(r, "on_default_branch"), patch.object(r, "latest_candidate", return_value=candidate or self.candidate), \
             patch.object(r.e, "api", return_value=subject or {"state": "open", "body": "Specification"}), \
             patch.object(r, "remote_config", return_value=self.config), \
             patch.object(r, "implementation", return_value=self.impl), \
             patch.object(r.e, "trusted_receipt", return_value="https://evidence") as verify:
            result = r.gate("o/r", 1, self.sha, self.artifact, actor)
            self.assertEqual(verify.call_args.kwargs["candidate_sha256"], r.e.sha256(r.e.encoded(self.candidate)))
            return result

    def test_gate_binds_acceptance_to_nomination_and_implementation(self):
        self.assertEqual(self.gate()["candidate"], self.candidate)

    def test_changed_spec_closed_issue_wrong_artifact_and_self_promotion_fail(self):
        cases = [{"subject": {"state": "open", "body": "Changed"}},
                 {"subject": {"state": "closed", "body": "Specification"}},
                 {"candidate": dict(self.candidate, artifact="sha256:" + "d" * 64)},
                 {"actor": "Builder"}]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(r.e.Failure):
                self.gate(**case)

    def test_unmerged_or_missing_implementation_is_rejected(self):
        with self.assertRaises(r.e.Failure):
            r.implementation("o/r", self.sha, [])
        with patch.object(r.e, "api", return_value={"merged": False}):
            with self.assertRaises(r.e.Failure):
                r.implementation("o/r", self.sha, [2])

    def test_merged_but_unreviewed_implementation_is_rejected(self):
        pr = {"merged": True, "base": {"repo": {"full_name": "o/r"}},
              "merge_commit_sha": self.sha, "head": {"sha": self.sha}, "user": {"login": "Builder"}}
        with patch.object(r.e, "api", side_effect=[pr, {"status": "identical"}]), patch.object(r.e, "pages", return_value=[]):
            with self.assertRaisesRegex(r.e.Failure, "approval"):
                r.implementation("o/r", self.sha, [2])

    def test_candidate_outside_default_branch_is_rejected(self):
        with patch.object(r.e, "api", side_effect=[{"default_branch": "main"}, {"status": "diverged"}]):
            with self.assertRaises(r.e.Failure):
                r.on_default_branch("o/r", self.sha)


    def test_transition_gate_binds_policy_and_nomination_to_receipt(self):
        provenance = {"number": 3, "head": "e" * 40, "merge": "d" * 40, "author": "PolicyBuilder"}
        candidate = dict(self.candidate, policy_sha="d" * 40, policy_review=provenance)
        with patch.object(r.e, "identity"), patch.object(r, "release_route", return_value=None), patch.object(r, "on_default_branch"), \
             patch.object(r, "latest_candidate", return_value=candidate), \
             patch.object(r.e, "api", return_value={"state": "open", "body": "Specification"}), \
             patch.object(r, "candidate_config", return_value=self.config) as policy, \
             patch.object(r, "reviewed_policy", return_value=provenance), \
             patch.object(r, "implementation", return_value=self.impl), \
             patch.object(r.e, "trusted_receipt", return_value="https://evidence") as verify:
            r.gate("o/r", 1, self.sha, self.artifact, "Reviewer")
            policy.assert_called_once_with("o/r", self.sha, self.artifact, "d" * 40)
            self.assertEqual(verify.call_args.kwargs["candidate_sha256"], r.e.sha256(r.e.encoded(candidate)))

    def test_changed_transition_policy_fails_before_receipt_lookup(self):
        with patch.object(r.e, "identity"), patch.object(r, "release_route", return_value=None), patch.object(r, "on_default_branch"), \
             patch.object(r, "latest_candidate", return_value=dict(self.candidate, policy_sha="d" * 40)), \
             patch.object(r.e, "api", return_value={"state": "open", "body": "Specification"}), \
             patch.object(r, "candidate_config", return_value=dict(self.config, validation=["changed"])), \
             patch.object(r, "reviewed_policy", return_value=None), \
             patch.object(r.e, "trusted_receipt") as verify, self.assertRaisesRegex(r.e.Failure, "configuration changed"):
            r.gate("o/r", 1, self.sha, self.artifact, "Reviewer")
        verify.assert_not_called()


class PolicyRevisionTests(unittest.TestCase):
    def setUp(self):
        self.sha, self.policy_sha = "a" * 40, "c" * 40
        self.artifact = "sha256:" + "b" * 64
        self.policy = {"validation": ["bin/check"], "retained_candidates": [
            {"sha": self.sha, "artifact": self.artifact, "validation": ["bin/ci"],
             "reason": "Pre-adoption source full suite"}]}

    def test_normal_candidate_keeps_source_policy(self):
        with patch.object(r, "remote_config", return_value=self.policy) as config:
            self.assertEqual(r.candidate_config("o/r", self.sha, self.artifact), self.policy)
            config.assert_called_once_with("o/r", self.sha)

    def test_transition_checks_default_ancestry_and_missing_original_config(self):
        with patch.object(r, "on_default_branch") as branch, \
             patch.object(r, "reviewed_policy") as reviewed, \
             patch.object(r, "source_has_config", return_value=False), \
             patch.object(r.e, "api", return_value={"status": "ahead"}), \
             patch.object(r, "remote_config", return_value=self.policy):
            config = r.candidate_config("o/r", self.sha, self.artifact, self.policy_sha)
            self.assertEqual(config["validation"], ["bin/ci"])
            branch.assert_called_once_with("o/r", self.policy_sha)
            reviewed.assert_called_once_with("o/r", self.policy_sha)

    def test_configured_source_or_non_descendant_policy_refused(self):
        for exists, status in [(True, "ahead"), (False, "diverged"), (False, "behind")]:
            with self.subTest(exists=exists, status=status), patch.object(r, "on_default_branch"), \
                 patch.object(r, "source_has_config", return_value=exists), \
                 patch.object(r.e, "api", return_value={"status": status}), \
                 patch.object(r, "remote_config", return_value=self.policy), self.assertRaises(r.e.Failure):
                r.candidate_config("o/r", self.sha, self.artifact, self.policy_sha)

    def test_symbolic_or_equal_policy_refused(self):
        for policy in ["main", self.sha]:
            with self.subTest(policy=policy), self.assertRaises(r.e.Failure):
                r.candidate_config("o/r", self.sha, self.artifact, policy)

    def test_source_tree_check_does_not_treat_truncation_as_absence(self):
        with patch.object(r.e, "api", return_value={"truncated": True, "tree": []}), self.assertRaises(r.e.Failure):
            r.source_has_config("o/r", self.sha)

    def test_unreviewed_direct_policy_push_is_refused(self):
        with patch.object(r.e, "api", return_value={"commit": {"tree": {"sha": "tree"}}}), \
             patch.object(r.e, "pages", return_value=[]), self.assertRaisesRegex(r.e.Failure, "independently reviewed"):
            r.reviewed_policy("o/r", self.policy_sha)

    def test_reviewed_policy_requires_exact_tree_and_independent_proof(self):
        pr = {"number": 3, "merged": True, "draft": False, "merge_commit_sha": self.policy_sha,
              "base": {"repo": {"full_name": "o/r"}}, "head": {"sha": "d" * 40}, "user": {"login": "Builder"}}
        def api(endpoint):
            if "/commits/" in endpoint:
                return {"commit": {"tree": {"sha": "tree"}}}
            if endpoint.endswith("/pulls/3"):
                return pr
            if endpoint.endswith("/permission"):
                return {"permission": "write"}
            raise AssertionError(endpoint)
        def pages(endpoint):
            if endpoint.endswith("/pulls"):
                return [{"number": 3}]
            return [{"user": {"login": "Reviewer"}}]
        with patch.object(r.e, "api", side_effect=api), patch.object(r.e, "pages", side_effect=pages), \
             patch.object(r.review, "approval", return_value=["Reviewer"]), \
             patch.object(r, "remote_config", return_value=self.policy), \
             patch.object(r.e, "trusted_receipt") as receipt:
            r.reviewed_policy("o/r", self.policy_sha)
            self.assertEqual(receipt.call_args.kwargs["eligible"], ["Reviewer"])
            receipt.side_effect = r.e.Failure("Missing proof")
            with self.assertRaises(r.e.Failure):
                r.reviewed_policy("o/r", self.policy_sha)


class PromotionTests(unittest.TestCase):
    def test_transition_refuses_generic_promotion_before_execution(self):
        with patch.object(r, "gate", return_value={"candidate": {"policy_sha": "c" * 40}}), \
             patch.object(r.e, "clean_head") as inspect, self.assertRaisesRegex(r.e.Failure, "runbook"):
            r.release(Path("source"), "o/r", 1, "a" * 40, "sha256:" + "b" * 64,
                      "Reviewer", Path("output"))
        inspect.assert_not_called()

    def test_resume_verifies_without_repeating_promotion(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            root.mkdir()
            output = Path(folder) / "receipt"
            output.mkdir()
            candidate = {"sha": "a" * 40, "artifact": "sha256:" + "b" * 64}
            config = {"promotion": ["echo promotion >> deployed"],
                      "release_verification": ["echo verified"], "rollback": ["echo restore"]}
            receipt = {"candidate": candidate, "state": "promotion", "commands": []}
            (output / "release.json").write_text(json.dumps(receipt))
            checked = {"candidate": candidate, "config": config, "acceptance": "https://evidence"}
            with patch.object(r, "gate", return_value=checked), \
                 patch.object(r.e, "clean_head", return_value="a" * 40), \
                 patch.object(r.e, "config_at", return_value=config):
                with self.assertRaises(r.e.Failure):
                    r.release(root, "o/r", 1, "a" * 40, candidate["artifact"], "Reviewer", output)
                result = r.release(root, "o/r", 1, "a" * 40, candidate["artifact"], "Reviewer", output, True)
            self.assertEqual(result["state"], "verified")
            self.assertFalse((root / "deployed").exists())
            self.assertEqual([c["phase"] for c in result["commands"]], ["release_verification"])

    def test_missing_promotion_capability_is_not_success(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            root.mkdir()
            config = {"promotion": [], "release_verification": ["true"], "rollback": ["true"]}
            with patch.object(r, "gate", return_value={"candidate": {}, "config": config}), \
                 patch.object(r.e, "clean_head", return_value="a" * 40), patch.object(r.e, "config_at", return_value=config):
                with self.assertRaises(r.e.Failure):
                    r.release(root, "o/r", 1, "a" * 40, "sha256:" + "b" * 64, "Reviewer", Path(folder) / "output")


class FinalizeTests(unittest.TestCase):
    """Release logs get the same redaction and check-before-posting as evidence."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.candidate = {"repo": "o/r", "issue": 1, "sha": "a" * 40, "artifact": "sha256:" + "b" * 64}
        self.config = {"release_verification": ["bin/verify"]}
        self.posts = []
        redactor = r.e.Redactor({f"{HOME}/synthuser"}, {"/private/tmp", "/tmp"}, {"synthuser"})
        stubs = [patch.object(r, "gate", return_value={"candidate": self.candidate, "config": self.config}),
                 patch.object(r.e, "local_redactor", return_value=redactor),
                 patch.object(r.e, "api", side_effect=self.api)]
        for stub in stubs:
            stub.start()
            self.addCleanup(stub.stop)

    def api(self, endpoint, payload):
        self.posts.append(payload["body"])
        return {"html_url": f"https://github.com/o/r/issues/1#issuecomment-{len(self.posts)}"}

    def finalize(self, log, summary="Release verified"):
        (self.folder / "command-1.log").write_bytes(log)
        receipt = {"candidate": self.candidate, "state": "verified",
                   "commands": [{"phase": "release_verification", "command": "bin/verify", "exit_code": 0,
                                 "log": "command-1.log", "sha256": r.e.sha256(log)}]}
        (self.folder / "release.json").write_text(json.dumps(receipt))
        with contextlib.redirect_stdout(None):
            r.finalize(self.folder / "release.json", "Reviewer", True, summary)
        return json.loads(self.posts[-1].split("\n```json\n", 1)[1].rsplit("\n```", 1)[0])

    def test_release_logs_are_redacted_with_both_hashes(self):
        log = f"deployed from {HOME}/synthuser/app via /tmp/synthuser-stage/x\n".encode()
        published = self.finalize(log)
        text = self.posts[0].split("\n\n", 1)[1]
        self.assertEqual(text, "deployed from ~/app via {tmp}/{user}-stage/x\n")
        self.assertEqual(published["redaction"], 2)
        self.assertEqual(published["logs"][0]["sha256"], r.e.sha256(text.encode()))
        self.assertEqual(published["logs"][0]["original_sha256"], r.e.sha256(log))

    def test_real_ci_log_scratch_folder_collapses_into_tmp(self):
        log = ci_log()
        published = self.finalize(log)
        text = self.posts[0].split("\n\n", 1)[1]
        self.assertEqual(text, CI_LOG_REDACTED)
        for value in ("claude-", CI_SLUG, CI_SESSION, "synthuser"):
            self.assertNotIn(value, "".join(self.posts))
        self.assertEqual(published["logs"][0]["sha256"], r.e.sha256(text.encode()))
        self.assertEqual(published["logs"][0]["original_sha256"], r.e.sha256(log))

    def test_nothing_to_redact_posts_the_log_unchanged(self):
        log = b"release verified; claude-501 ran in /srv/app\n"
        published = self.finalize(log)
        self.assertEqual(self.posts[0].split("\n\n", 1)[1].encode(), log)
        self.assertEqual(published["logs"][0]["sha256"], published["logs"][0]["original_sha256"])

    def test_scratch_folder_remainder_posts_nothing(self):
        with self.assertRaisesRegex(r.e.Failure, "Claude scratch"):
            self.finalize(f"x/tmp/{CI_SCRATCH}/a\n".encode())
        self.assertEqual(self.posts, [])

    def test_sha256_receipt_with_a_running_commit_claim_posts_nothing(self):
        receipt = {"candidate": self.candidate, "state": "verified", "git_release": {"url": "https://x.example/up", "running_commit": "a" * 40},
                   "commands": [{"phase": "release_verification", "command": "bin/verify", "exit_code": 0,
                                 "log": "command-1.log", "sha256": r.e.sha256(b"ok\n")}]}
        (self.folder / "command-1.log").write_bytes(b"ok\n")
        (self.folder / "release.json").write_text(json.dumps(receipt))
        with self.assertRaisesRegex(r.e.Failure, "Only a declared git-built release"):
            r.finalize(self.folder / "release.json", "Reviewer", True, "Released")
        self.assertEqual(self.posts, [])

    def test_leftover_or_oversized_receipt_posts_nothing(self):
        for summary, message in [(f"see {HOME}/synthuser/notes", "summary"), ("x" * 60000, "too large")]:
            with self.subTest(message=message):
                with self.assertRaisesRegex(r.e.Failure, message):
                    self.finalize(b"ok\n", summary)
                self.assertEqual(self.posts, [])



SHA, ART, MAIN_HEAD = "a" * 40, "sha256:" + "b" * 64, "d" * 40
IMPL_HEAD, DECL, DECL_PARENT, DECL_HEAD, DECL_BASE = "c" * 40, "1" * 40, "2" * 40, "3" * 40, "4" * 40
DECL_MERGE_BASE, FIX, FIX_HEAD = "5" * 40, "6" * 40, "7" * 40
CANDIDATE_CONFIG = {"delivery_profile": "artifact", "acceptance": ["bin/accept"], "validation": ["bin/ci"]}
DECLARED = {"delivery_profile": "artifact", "validation": ["bin/ci"], "maintenance_branches": ["2.x"]}
UNDECLARED = {"delivery_profile": "artifact", "validation": ["bin/ci"]}


def contents(config):
    import base64
    return {"content": base64.b64encode(json.dumps(config).encode()).decode()}


def pr(number, head, base_ref="main", base_sha="e" * 40, author="Builder", merge=SHA):
    return {"number": number, "merged": True, "merged_at": "2026-12-01T00:00:00Z", "draft": False,
            "merge_commit_sha": merge, "head": {"sha": head}, "user": {"login": author},
            "base": {"repo": {"full_name": "o/r"}, "ref": base_ref, "sha": base_sha}}


def approved(head):
    return [{"id": 1, "state": "APPROVED", "user": {"login": "Reviewer"}, "commit_id": head,
             "submitted_at": "2026-12-01T00:00:00Z"}]


class FakeGitHub:
    """Answers exact endpoints only and records every call, so an extra call or a read at the wrong ref fails."""

    def __init__(self, routes):
        self.routes, self.calls, self.posts = routes, [], []

    def api(self, endpoint, payload=None):
        self.calls.append(endpoint)
        if payload is not None and endpoint != "graphql":
            self.posts.append(payload)
            return {"html_url": "https://github.com/o/r/issues/1#issuecomment-9"}
        if endpoint not in self.routes:
            raise AssertionError(f"Unexpected request {endpoint}")
        value = self.routes[endpoint]
        if isinstance(value, Exception):
            raise value
        return json.loads(json.dumps(value))


def default_routes():
    routes = {
        "user": {"login": "Reviewer"},
        "repos/o/r": {"default_branch": "main"},
        f"repos/o/r/compare/{SHA}...main": {"status": "ahead"},
        "repos/o/r/issues/1": {"state": "open", "body": "Specification"},
        f"repos/o/r/contents/.sdlc/config.json?ref={SHA}": contents(CANDIDATE_CONFIG),
        "repos/o/r/pulls/2": pr(2, IMPL_HEAD),
        f"repos/o/r/compare/{SHA}...{SHA}": {"status": "identical"},
        "repos/o/r/pulls/2/reviews?per_page=100&page=1": approved(IMPL_HEAD),
    }
    for login in ("Reviewer", "Builder", "Maintainer"):
        routes[f"repos/o/r/collaborators/{login}/permission"] = {"permission": "write"}
    # The default branch's policy, read on every release since the git-built route (#48).
    routes["repos/o/r/commits/main"] = {"sha": MAIN_HEAD}
    has_config(routes, MAIN_HEAD)
    routes[f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}"] = contents(UNDECLARED)
    return routes


def nomination_comment(candidate):
    return [{"id": 9, "user": {"login": "Reviewer"},
             "body": r.MARKER + "\n```json\n" + json.dumps(candidate, indent=2) + "\n```"}]


class DefaultBranchUnchangedTests(unittest.TestCase):
    """Calls, nomination and environment of a default-branch release, captured from main before this change."""

    def nominate(self, github, **kwargs):
        with tempfile.TemporaryDirectory() as folder, patch.object(r.e, "api", side_effect=github.api), \
             patch.object(r.review, "gh", side_effect=github.api), contextlib.redirect_stdout(None):
            return r.nominate("o/r", 1, SHA, ART, [2], "Reviewer", Path(folder) / "candidate.json", **kwargs)

    def gated(self, github, candidate):
        github.routes["repos/o/r/issues/1/comments?per_page=100&page=1"] = nomination_comment(candidate)

        def trusted(*args, **kwargs):
            # A sha256 release's acceptance receipt is checked as sha256, never as a commit artifact.
            self.assertIs(kwargs.get("git"), False)
            return "https://evidence"
        return patch.multiple(r.e, api=github.api, trusted_receipt=trusted)

    def test_default_nomination_calls_and_record(self):
        github = FakeGitHub(default_routes())
        candidate = self.nominate(github)
        self.assertNotIn("branch", candidate)
        self.assertEqual(github.calls, DEFAULT_NOMINATE_CALLS)
        # The nomination main posts, field for field.
        self.assertEqual(candidate, {"schema": 1, "repo": "o/r", "issue": 1, "sha": SHA, "artifact": ART,
                                     "implementation": [{"number": 2, "head": IMPL_HEAD, "merge": SHA, "author": "Builder"}],
                                     "spec_sha256": r.e.sha256(b"Specification"),
                                     "config_sha256": r.e.sha256(r.e.encoded(CANDIDATE_CONFIG))})

    def test_default_gate_calls(self):
        github = FakeGitHub(default_routes())
        candidate = self.nominate(github)
        github.calls.clear()
        with self.gated(github, candidate), patch.object(r.review, "gh", side_effect=github.api):
            r.gate("o/r", 1, SHA, ART, "Reviewer")
        self.assertEqual(github.calls, DEFAULT_GATE_CALLS)

    def test_off_default_gate_keeps_its_message_and_order(self):
        github = FakeGitHub(default_routes())
        candidate = self.nominate(github)
        github.routes[f"repos/o/r/compare/{SHA}...main"] = {"status": "diverged"}
        malformed = [{"id": 9, "user": {"login": "Reviewer"}, "body": r.MARKER + "\n```json\n{bad\n```"}]
        for name, comments, calls in [("nominated", nomination_comment(candidate), OFF_DEFAULT_GATE_CALLS),
                                      ("missing", [], OFF_DEFAULT_GATE_CALLS[:-1]),
                                      ("malformed", malformed, OFF_DEFAULT_GATE_CALLS)]:
            with self.subTest(name):
                github.calls.clear()
                github.routes["repos/o/r/issues/1/comments?per_page=100&page=1"] = comments
                with patch.object(r.e, "api", side_effect=github.api), \
                     self.assertRaisesRegex(r.e.Failure, "^Release candidate must be on the default branch$"):
                    r.gate("o/r", 1, SHA, ART, "Reviewer")
                self.assertEqual(github.calls, calls)

    def test_default_promotion_environment_drops_a_leftover_maintenance_branch(self):
        github = FakeGitHub(default_routes())
        candidate = self.nominate(github)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            root.mkdir()
            config = dict(CANDIDATE_CONFIG, promotion=['printf %s "${RELEASE_MAINTENANCE_BRANCH-unset}" > seen'],
                          release_verification=["true"], rollback=["true"])
            github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={SHA}"] = contents(config)
            candidate = self.nominate(FakeGitHub(dict(github.routes)))
            github.calls.clear()
            with self.gated(github, candidate), patch.object(r.review, "gh", side_effect=github.api), \
                 patch.object(r.e, "clean_head", return_value=SHA), patch.object(r.e, "config_at", return_value=config), \
                 patch.dict(os.environ, {"RELEASE_MAINTENANCE_BRANCH": "2.x"}), contextlib.redirect_stdout(None):
                r.release(root, "o/r", 1, SHA, ART, "Reviewer", Path(folder) / "release")
            self.assertEqual((root / "seen").read_text(), "unset")
            self.assertEqual(github.calls, DEFAULT_GATE_CALLS)

    def test_default_record_calls(self):
        github = FakeGitHub(default_routes())
        candidate = self.nominate(github)
        github.calls.clear()
        with tempfile.TemporaryDirectory() as folder, self.gated(github, candidate), \
             patch.object(r.review, "gh", side_effect=github.api), \
             patch.object(r.e, "report_passes", return_value=True), contextlib.redirect_stdout(None):
            report = Path(folder) / "report.json"
            report.write_text(json.dumps({"previous_artifact": "initial release", "recovery": "Redeploy"}))
            receipt = r.record_runbook("o/r", 1, SHA, ART, "Reviewer", report, Path(folder) / "release.json")
        self.assertEqual(github.calls, DEFAULT_GATE_CALLS)
        self.assertNotIn("git_release", receipt)

    def test_default_promotion_environment_drops_a_leftover_deploy_id_file(self):
        github = FakeGitHub(default_routes())
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            root.mkdir()
            config = dict(CANDIDATE_CONFIG, promotion=['printf %s "${RELEASE_DEPLOY_ID_FILE-unset}" > seen'],
                          release_verification=["true"], rollback=["true"])
            github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={SHA}"] = contents(config)
            candidate = self.nominate(github)
            with self.gated(github, candidate), patch.object(r.review, "gh", side_effect=github.api), \
                 patch.object(r.e, "clean_head", return_value=SHA), patch.object(r.e, "config_at", return_value=config), \
                 patch.object(r, "served_commit") as live, \
                 patch.dict(os.environ, {"RELEASE_DEPLOY_ID_FILE": str(Path(folder) / "leftover")}), \
                 contextlib.redirect_stdout(None):
                receipt = r.release(root, "o/r", 1, SHA, ART, "Reviewer", Path(folder) / "release")
            self.assertEqual((root / "seen").read_text(), "unset")
            self.assertNotIn("git_release", receipt)
            live.assert_not_called()

    def test_non_sha256_artifacts_keep_todays_refusal(self):
        for artifact in (None, "", SHA, SHA[:7], "main", "image:latest"):
            with self.subTest(artifact=artifact), \
                 self.assertRaisesRegex(r.e.Failure, "^Full commit and immutable artifact digest required$"):
                with tempfile.TemporaryDirectory() as folder, patch.object(r.e, "api", side_effect=FakeGitHub(default_routes()).api):
                    r.nominate("o/r", 1, SHA, artifact, [2], "Reviewer", Path(folder) / "candidate.json")

    def test_hand_written_null_artifact_nomination_is_refused(self):
        github = FakeGitHub(default_routes())
        candidate = dict(self.nominate(github), artifact=None)
        for artifact, message in ((ART, "differs from latest nomination"), (SHA, "^Full commit and immutable")):
            with self.subTest(artifact=artifact), self.gated(github, candidate), \
                 patch.object(r.review, "gh", side_effect=github.api), self.assertRaisesRegex(r.e.Failure, message):
                r.gate("o/r", 1, SHA, artifact, "Reviewer")

    def test_null_artifact_release_report_is_refused(self):
        checked = {"candidate": {}, "acceptance": "https://evidence", "config": {"release_criteria": ["live"]}}
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "gate", return_value=checked):
            report = Path(folder) / "report.json"
            report.write_text(json.dumps({"repo": "o/r", "sha": SHA, "artifact": None, "scenarios": [],
                                          "previous_artifact": "initial release", "recovery": "Redeploy"}))
            with self.assertRaisesRegex(r.e.Failure, "exact repository, commit and artifact"):
                r.record_runbook("o/r", 1, SHA, ART, "Reviewer", report, Path(folder) / "release.json")

    def test_failed_policy_read_refuses(self):
        routes = default_routes()
        routes["repos/o/r/commits/main"] = r.e.Failure("GitHub request failed; no success attested")
        with self.assertRaisesRegex(r.e.Failure, "GitHub request failed"):
            self.nominate(FakeGitHub(routes))


# Captured by running these tests against main's tool (b66fc35) before #45. Since #48 every nominate
# and gate also reads the default branch's policy (PRESENCE) straight after the identity check, on purpose.
IDENTITY = ["user", "repos/o/r/collaborators/Reviewer/permission"]
PRESENCE = ["repos/o/r", "repos/o/r/commits/main", f"repos/o/r/git/trees/{MAIN_HEAD}", "repos/o/r/git/trees/policy-tree",
            f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}"]
ON_DEFAULT = ["repos/o/r", f"repos/o/r/compare/{SHA}...main"]
IMPLEMENTATION = ["repos/o/r/pulls/2", f"repos/o/r/compare/{SHA}...{SHA}",
                  "repos/o/r/pulls/2/reviews?per_page=100&page=1", "repos/o/r/collaborators/Reviewer/permission"]
NOMINATION_READ = ["repos/o/r/issues/1/comments?per_page=100&page=1", "repos/o/r/collaborators/Reviewer/permission"]
DEFAULT_NOMINATE_CALLS = IDENTITY + PRESENCE + ON_DEFAULT + ["repos/o/r/issues/1", f"repos/o/r/contents/.sdlc/config.json?ref={SHA}"] \
    + IMPLEMENTATION + ["repos/o/r/issues/1/comments"]
DEFAULT_GATE_CALLS = IDENTITY + PRESENCE + ON_DEFAULT + NOMINATION_READ + ["repos/o/r/issues/1",
                                                                f"repos/o/r/contents/.sdlc/config.json?ref={SHA}"] + IMPLEMENTATION
# On main a refused gate stopped after ON_DEFAULT; it now also reads the nomination, and nothing else.
OFF_DEFAULT_GATE_CALLS = IDENTITY + PRESENCE + ON_DEFAULT + NOMINATION_READ


LATER, MERGE, REVOKE, SIDE, OLD_HEAD, PUSH = "8" * 40, "9" * 40, "0" * 40, "ab" * 20, "cd" * 20, "ef" * 20
HISTORY = f"repos/o/r/commits?sha={MAIN_HEAD}&per_page=100"


def has_config(routes, *shas):
    for sha in shas:
        routes[f"repos/o/r/git/trees/{sha}"] = {"tree": [{"path": ".sdlc", "type": "tree", "sha": "policy-tree"}]}
    routes["repos/o/r/git/trees/policy-tree"] = {"tree": [{"path": "config.json"}]}


def chain(routes, *steps, made_by=None):
    """Main's history from its head: (commit, parents, id of its .sdlc tree or None) per commit.

    Commits are GitHub-made and signed unless made_by maps a commit to (committer email, verified)."""
    made_by = made_by or {}
    routes[HISTORY] = [{"sha": sha, "parents": [{"sha": p} for p in parents],
                        "commit": {"tree": {"sha": f"root-{sha}"},
                                   "committer": {"name": "GitHub", "email": made_by.get(sha, ("noreply@github.com", True))[0]},
                                   "verification": {"verified": made_by.get(sha, ("noreply@github.com", True))[1]}}}
                       for sha, parents, _ in steps]
    for sha, _, policy in steps:
        routes[f"repos/o/r/git/trees/root-{sha}"] = {"tree": [{"path": ".sdlc", "type": "tree", "sha": policy}]
                                                     if policy else [{"path": "README.md", "type": "blob", "sha": "x"}]}


def maintenance_routes():
    """A 2.x candidate: declared on main by reviewed PR 5, one fix merged into 2.x by reviewed PR 7."""
    routes = default_routes()
    routes[f"repos/o/r/compare/{SHA}...main"] = {"status": "diverged"}
    routes["repos/o/r/commits/main"] = {"sha": MAIN_HEAD}
    has_config(routes, MAIN_HEAD, DECL, DECL_PARENT, DECL_HEAD, DECL_MERGE_BASE, LATER, MERGE, REVOKE)
    for sha in (MAIN_HEAD, DECL, DECL_HEAD, MERGE):
        routes[f"repos/o/r/contents/.sdlc/config.json?ref={sha}"] = contents(DECLARED)
    routes[f"repos/o/r/contents/.sdlc/config.json?ref={LATER}"] = contents(dict(DECLARED, required_checks=["ci"]))
    for sha in (DECL_PARENT, DECL_MERGE_BASE, REVOKE):
        routes[f"repos/o/r/contents/.sdlc/config.json?ref={sha}"] = contents(UNDECLARED)
    chain(routes, (MAIN_HEAD, [DECL], "declared"), (DECL, [DECL_PARENT], "declared"), (DECL_PARENT, [], "undeclared"))
    routes[f"repos/o/r/commits/{DECL}/pulls?per_page=100&page=1"] = [pr(5, DECL_HEAD, base_sha=DECL_BASE, merge=DECL)]
    routes["repos/o/r/pulls/5/reviews?per_page=100&page=1"] = approved(DECL_HEAD)
    routes[f"repos/o/r/compare/{DECL_BASE}...{DECL_HEAD}"] = {"merge_base_commit": {"sha": DECL_MERGE_BASE}}
    routes[f"repos/o/r/compare/{SHA}...refs/heads/2.x"] = {"status": "identical"}
    routes[f"repos/o/r/compare/{MAIN_HEAD}...{SHA}?per_page=100&page=1"] = {"commits": [{"sha": FIX}], "total_commits": 1}
    routes[f"repos/o/r/commits/{FIX}?per_page=100&page=1"] = {"files": [{"filename": "app.py"}]}
    routes[f"repos/o/r/commits/{FIX}/pulls?per_page=100&page=1"] = [pr(7, FIX_HEAD, base_ref="2.x", merge=FIX)]
    routes["repos/o/r/pulls/7/reviews?per_page=100&page=1"] = approved(FIX_HEAD)
    return routes


class MaintenanceBranchTests(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub(maintenance_routes())
        self.evidence = []
        stubs = [patch.object(r.e, "api", side_effect=self.github.api),
                 patch.object(r.review, "gh", side_effect=self.github.api),
                 patch.object(r.review, "published_local_evidence",
                              side_effect=lambda repo, pr, reviewers: self.evidence.append(pr["number"])),
                 patch.object(r.e, "trusted_receipt", return_value="https://evidence")]
        for stub in stubs:
            stub.start()
            self.addCleanup(stub.stop)

    def nominate(self, branch="2.x", **kwargs):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(None):
            return r.nominate("o/r", 1, SHA, ART, [2], "Reviewer", Path(folder) / "candidate.json", branch=branch, **kwargs)

    def gate(self, candidate):
        self.github.routes["repos/o/r/issues/1/comments?per_page=100&page=1"] = nomination_comment(candidate)
        return r.gate("o/r", 1, SHA, ART, "Reviewer")

    def refused(self, message, **kwargs):
        with self.assertRaisesRegex(r.e.Failure, message):
            self.nominate(**kwargs)

    def refused_with(self, changes):
        for name, (message, change) in changes.items():
            with self.subTest(name):
                self.github.routes = maintenance_routes()
                self.github.routes.update(change)
                with self.assertRaisesRegex(r.e.Failure, message):
                    self.nominate()

    def test_declared_reviewed_branch_is_nominated_gated_and_promoted(self):
        candidate = self.nominate()
        self.assertEqual(candidate["branch"], "2.x")
        self.assertEqual(self.evidence, [5, 7])
        checked = self.gate(candidate)
        self.assertEqual(checked["candidate"], candidate)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            root.mkdir()
            config = {"promotion": ['printf %s "$RELEASE_MAINTENANCE_BRANCH" > seen'],
                      "release_verification": ["true"], "rollback": ["true"]}
            with patch.object(r, "gate", return_value=dict(checked, config=config)), \
                 patch.object(r.e, "clean_head", return_value=SHA), patch.object(r.e, "config_at", return_value=config), \
                 contextlib.redirect_stdout(None):
                r.release(root, "o/r", 1, SHA, ART, "Reviewer", Path(folder) / "release")
            self.assertEqual((root / "seen").read_text(), "2.x")

    def later_change(self):
        """main: a later reviewed PR changes another key on top of the declaration."""
        chain(self.github.routes, (MAIN_HEAD, [LATER], "later"), (LATER, [DECL], "later"),
              (DECL, [DECL_PARENT], "declared"), (DECL_PARENT, [], "undeclared"))
        self.github.routes[f"repos/o/r/commits/{LATER}/pulls?per_page=100&page=1"] = [
            pr(6, DECL_HEAD, base_sha=DECL_BASE, merge=LATER)]

    def test_later_unrelated_reviewed_config_change_keeps_the_declaration(self):
        self.later_change()
        self.assertEqual(self.nominate()["branch"], "2.x")
        self.assertNotIn(f"repos/o/r/commits/{LATER}/pulls?per_page=100&page=1", self.github.calls)

    def test_declaration_merged_by_merge_commit(self):
        # PR 5 is merged by MERGE, whose first parent lacks the declaration. Main then contains the
        # PR head, so the "before" value must come from the PR's own base, never from main.
        chain(self.github.routes, (MAIN_HEAD, [MERGE], "declared"), (MERGE, [DECL_PARENT, DECL_HEAD], "declared"),
              (DECL_HEAD, [DECL_PARENT], "declared"), (DECL_PARENT, [], "undeclared"))
        self.github.routes[f"repos/o/r/commits/{MERGE}/pulls?per_page=100&page=1"] = [
            pr(5, DECL_HEAD, base_sha=DECL_PARENT, merge=MERGE)]
        self.github.routes[f"repos/o/r/compare/{DECL_PARENT}...{DECL_HEAD}"] = {"merge_base_commit": {"sha": DECL_MERGE_BASE}}
        self.github.routes[f"repos/o/r/compare/main...{DECL_HEAD}"] = {"merge_base_commit": {"sha": DECL_HEAD}}
        self.assertEqual(self.nominate()["branch"], "2.x")
        self.assertNotIn(f"repos/o/r/compare/main...{DECL_HEAD}", self.github.calls)

    def test_revoked_declaration_restored_by_a_pushed_merge_is_refused(self):
        # A reviewed PR revoked the declaration (REVOKE); a direct-pushed merge of an old branch restored it.
        # Path-filtered history would hide both and land on the reviewed DECL; the first-parent walk does not.
        chain(self.github.routes, (MAIN_HEAD, [REVOKE, DECL_HEAD], "declared"), (REVOKE, [DECL], "undeclared"),
              (DECL_HEAD, [DECL_PARENT], "declared"), (DECL, [DECL_PARENT], "declared"), (DECL_PARENT, [], "undeclared"))
        self.github.routes[f"repos/o/r/commits/{MAIN_HEAD}/pulls?per_page=100&page=1"] = []
        self.refused("no merged PR association")

    def side_first_merge(self, made_by=None):
        """main's head is a merge with a declared side branch first and the revoked main second."""
        chain(self.github.routes, (MAIN_HEAD, [SIDE, REVOKE], "declared"), (SIDE, [DECL], "declared"),
              (REVOKE, [DECL], "undeclared"), (DECL, [DECL_PARENT], "declared"), (DECL_PARENT, [], "undeclared"),
              made_by=made_by)
        has_config(self.github.routes, SIDE)
        self.github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={SIDE}"] = contents(DECLARED)

    def merged_by(self, merge_pr):
        self.github.routes[f"repos/o/r/commits/{MAIN_HEAD}/pulls?per_page=100&page=1"] = [merge_pr]
        self.github.routes["repos/o/r/pulls/8/reviews?per_page=100&page=1"] = approved(merge_pr["head"]["sha"])

    def test_pushed_merge_with_the_side_branch_first_is_refused(self):
        self.side_first_merge()
        self.github.routes[f"repos/o/r/commits/{MAIN_HEAD}/pulls?per_page=100&page=1"] = []
        self.refused("no merged PR association")

    def test_pushed_merge_whose_parents_agree_is_refused(self):
        # Code review: M = [DECL, PUSH] holds the same value as both parents, hiding a reviewed REVOKE
        # and a direct PUSH that restored the declaration. Every merge must be a reviewed PR's merge.
        chain(self.github.routes, (MAIN_HEAD, [DECL, PUSH], "declared"), (PUSH, [REVOKE], "declared"),
              (REVOKE, [DECL], "undeclared"), (DECL, [DECL_PARENT], "declared"), (DECL_PARENT, [], "undeclared"))
        self.github.routes[f"repos/o/r/commits/{MAIN_HEAD}/pulls?per_page=100&page=1"] = []
        self.refused("no merged PR association")

    def test_hand_built_merge_must_match_its_pr_exactly(self):
        # Each case satisfies all conditions but one: GitHub made and signed the merge, it is the
        # PR's merge commit, and the PR head is among the other parents.
        own_merge = "must be a reviewed PR's own merge"
        github_pr = pr(8, REVOKE, merge=MAIN_HEAD)
        for name, merge_pr, made_by in (
                ("unsigned merge", github_pr, {MAIN_HEAD: ("noreply@github.com", False)}),
                ("merge committed by someone else", github_pr, {MAIN_HEAD: ("maintainer@example.com", True)}),
                ("another commit is the PR's merge", pr(8, REVOKE, merge=LATER), None),
                ("PR head is the first parent", pr(8, SIDE, merge=MAIN_HEAD), None)):
            with self.subTest(name):
                self.github.routes = maintenance_routes()
                self.side_first_merge(made_by)
                self.merged_by(merge_pr)
                self.refused(own_merge)

    def older_branch_merge(self, merge_pr):
        # PR 8 branched before the declaration; GitHub's merge puts main first, so the walk continues to DECL.
        chain(self.github.routes, (MAIN_HEAD, [DECL, OLD_HEAD], "declared"), (OLD_HEAD, [DECL_PARENT], "undeclared"),
              (DECL, [DECL_PARENT], "declared"), (DECL_PARENT, [], "undeclared"))
        self.merged_by(merge_pr)

    def test_reviewed_merge_of_a_branch_older_than_the_declaration_passes(self):
        # base.sha is stale (main moved while PR 8 was open), as on mandalore #139; GitHub's signature decides.
        self.older_branch_merge(pr(8, OLD_HEAD, base_sha=DECL_BASE, merge=MAIN_HEAD))
        self.assertEqual(self.nominate()["branch"], "2.x")
        self.assertEqual(self.evidence, [8, 5, 7])

    def test_merge_of_a_pr_into_another_branch_is_refused(self):
        self.older_branch_merge(pr(8, OLD_HEAD, base_ref="2.x", merge=MAIN_HEAD))
        self.refused("no merged PR association")

    def test_undeclared_or_candidate_only_declaration_is_refused(self):
        routes = self.github.routes
        routes[f"repos/o/r/contents/.sdlc/config.json?ref={SHA}"] = contents(
            dict(CANDIDATE_CONFIG, maintenance_branches=["2.x"]))
        for value in (UNDECLARED, dict(UNDECLARED, maintenance_branches=["3.x"])):
            with self.subTest(value=value):
                routes[f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}"] = contents(value)
                self.refused("2.x is not a declared maintenance branch")
        self.assertNotIn(f"repos/o/r/contents/.sdlc/config.json?ref={SHA}", self.github.calls)

    def test_invalid_declarations_are_refused(self):
        for value in ("2.x", ["2.x", "2.x"], ["2.x", "release/x"], ["2.x", "2.x/extra"], ["2.x", 2], {"2.x": True}):
            with self.subTest(value=value):
                self.github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}"] = contents(
                    dict(UNDECLARED, maintenance_branches=value))
                self.refused("Invalid maintenance branch declaration")

    def test_duplicate_keys_in_the_policy_are_refused(self):
        # json.loads keeps the last duplicate, so a revocation could delete one copy and change nothing.
        import base64
        text = '{"maintenance_branches": ["2.x"], "validation": ["bin/ci"], "maintenance_branches": ["2.x"]}'
        duplicate = {"content": base64.b64encode(text.encode()).decode()}
        for sha in (MAIN_HEAD, DECL_PARENT):
            with self.subTest(sha=sha):
                self.github.routes = maintenance_routes()
                self.github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={sha}"] = duplicate
                self.refused("duplicate key")

    def test_default_branch_cannot_be_declared(self):
        self.github.routes["repos/o/r"] = {"default_branch": "2.x"}
        self.github.routes["repos/o/r/commits/2.x"] = {"sha": MAIN_HEAD}
        self.refused("Invalid maintenance branch declaration")

    def test_unreviewed_declaration_is_refused(self):
        self.refused_with({
            "direct push": ("no merged PR association", {f"repos/o/r/commits/{DECL}/pulls?per_page=100&page=1": []}),
            "PR into another branch": ("no merged PR association", {f"repos/o/r/commits/{DECL}/pulls?per_page=100&page=1": [
                pr(5, DECL_HEAD, base_ref="2.x", base_sha=DECL_BASE, merge=DECL)]}),
            "unapproved PR": ("lacks independent", {"repos/o/r/pulls/5/reviews?per_page=100&page=1": []}),
            "PR diff did not make the change": ("not made by its reviewed PR", {
                f"repos/o/r/contents/.sdlc/config.json?ref={DECL_MERGE_BASE}": contents(DECLARED)}),
            "PR head differs": ("not made by its reviewed PR", {f"repos/o/r/contents/.sdlc/config.json?ref={DECL_HEAD}": contents(
                dict(DECLARED, maintenance_branches=["1.x", "2.x"]))}),
            "history unavailable": ("Cannot establish default branch history", {HISTORY: []}),
        })

    def test_direct_push_laundered_by_a_later_reviewed_pr_is_refused(self):
        self.later_change()
        self.github.routes[f"repos/o/r/commits/{DECL}/pulls?per_page=100&page=1"] = []
        self.refused("no merged PR association")

    def test_declaration_walk_fails_closed_at_its_bound(self):
        with patch.object(r, "DECLARATION_COMMITS", 1):
            self.refused("exceeds the review bound")

    def test_declaration_api_errors_never_read_as_absent(self):
        failed = r.e.Failure("GitHub request failed; no success attested")
        for route in (f"repos/o/r/git/trees/{DECL_PARENT}", f"repos/o/r/git/trees/root-{DECL_PARENT}", HISTORY):
            with self.subTest(route=route):
                self.github.routes = maintenance_routes()
                self.github.routes[route] = failed
                self.refused("GitHub request failed")

    def test_candidate_outside_the_branch_is_refused(self):
        self.github.routes[f"repos/o/r/compare/{SHA}...refs/heads/2.x"] = {"status": "diverged"}
        self.refused("must be on maintenance branch 2.x")

    def test_transition_policy_cannot_be_combined(self):
        self.refused("transition policy", policy_sha="f" * 40)
        self.assertEqual(self.github.calls, IDENTITY)
        candidate = self.nominate()
        self.github.calls.clear()
        with self.assertRaisesRegex(r.e.Failure, "transition policy"):
            self.gate(dict(candidate, policy_sha="f" * 40))
        self.assertEqual(self.github.calls, IDENTITY + PRESENCE + ON_DEFAULT + NOMINATION_READ)

    def test_unreviewed_or_misdirected_range_commit_is_refused(self):
        self.refused_with({
            "no PR": ("no merged PR association", {f"repos/o/r/commits/{FIX}/pulls?per_page=100&page=1": []}),
            "PR into main": ("no merged PR association", {f"repos/o/r/commits/{FIX}/pulls?per_page=100&page=1": [pr(7, FIX_HEAD, merge=FIX)]}),
            "unapproved PR": ("lacks independent", {"repos/o/r/pulls/7/reviews?per_page=100&page=1": []}),
        })

    def test_range_fails_closed_at_its_bound(self):
        self.github.routes[f"repos/o/r/compare/{MAIN_HEAD}...{SHA}?per_page=100&page=1"] = {
            "commits": [{"sha": FIX}] * 100, "total_commits": 101}
        with patch.object(r, "RANGE_PAGES", 1):
            self.refused("Maintenance range exceeds the review bound")

    def test_gate_rechecks_the_branch_even_on_the_default_branch(self):
        candidate = self.nominate()
        self.github.routes[f"repos/o/r/compare/{SHA}...main"] = {"status": "ahead"}
        self.github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}"] = contents(UNDECLARED)
        with self.assertRaisesRegex(r.e.Failure, "2.x is not a declared maintenance branch"):
            self.gate(candidate)


class MaintenanceFinalizeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.candidate = {"repo": "o/r", "issue": 1, "sha": SHA, "artifact": ART, "branch": "2.x"}
        self.github = FakeGitHub({
            "graphql": {"data": {"repository": {"latestRelease": {"tagCommit": {"oid": MAIN_HEAD}}}}},
            "repos/o/r": {"default_branch": "main"},
            f"repos/o/r/compare/{MAIN_HEAD}...main": {"status": "identical"},
            f"repos/o/r/compare/{SHA}...main": {"status": "diverged"},
        })
        self.tags("v2.6.1")
        redactor = r.e.Redactor({f"{HOME}/synthuser"}, {"/private/tmp", "/tmp"}, {"synthuser"})
        stubs = [patch.object(r, "gate", return_value={"candidate": self.candidate,
                                                       "config": {"release_verification": ["bin/verify"]}}),
                 patch.object(r.e, "local_redactor", return_value=redactor),
                 patch.object(r.e, "api", side_effect=self.github.api)]
        for stub in stubs:
            stub.start()
            self.addCleanup(stub.stop)

    def tags(self, *names):
        # Tags on other commits are listed too and must not count for or against the candidate.
        self.github.routes["repos/o/r/tags?per_page=100&page=1"] = [{"name": "v3.0.0", "commit": {"sha": MAIN_HEAD}}] + [
            {"name": n, "commit": {"sha": SHA}} for n in names]

    def latest(self, sha):
        self.github.routes["graphql"] = {"data": {"repository": {"latestRelease": {"tagCommit": {"oid": sha}}}}}

    def finalize(self):
        receipt = {"candidate": self.candidate, "state": "verified",
                   "commands": [{"phase": "release_verification", "command": "bin/verify", "exit_code": 0,
                                 "log": "command-1.log", "sha256": r.e.sha256(b"ok\n")}]}
        (self.folder / "command-1.log").write_bytes(b"ok\n")
        (self.folder / "release.json").write_text(json.dumps(receipt))
        with contextlib.redirect_stdout(None):
            r.finalize(self.folder / "release.json", "Reviewer", True, "Released 2.6.1")

    def receipts(self):
        return [p for p in self.github.posts if "sdlc-release-v1" in p["body"]]

    def test_in_line_tag_and_default_branch_latest_pass(self):
        for tags in (["v2.6.1"], ["2.6.1", "prod-2026.12.01-aaaaaaa"]):
            with self.subTest(tags=tags):
                self.tags(*tags)
                self.finalize()
        self.assertEqual(len(self.receipts()), 2)

    def test_no_latest_release_passes(self):
        self.github.routes["graphql"] = {"data": {"repository": {"latestRelease": None}}}
        self.finalize()
        self.assertEqual(len(self.receipts()), 1)

    def test_out_of_line_or_missing_version_tag_is_refused_before_posting(self):
        for tags, message in ((["v3.0.0"], "outside 2"), (["v2.6.1", "v3.0.0"], "outside 2"),
                              (["v20.1.0"], "outside 2"), (["prod-2026.12.01-aaaaaaa"], "needs a 2"), ((), "needs a 2")):
            with self.subTest(tags=tags):
                self.tags(*tags)
                with self.assertRaisesRegex(r.e.Failure, message):
                    self.finalize()
        self.assertEqual(self.github.posts, [])

    def test_latest_off_the_default_branch_or_unknown_is_refused(self):
        unknown = "Cannot establish the latest release"
        for response, message in (({"data": {"repository": {"latestRelease": {"tagCommit": {"oid": SHA}}}}},
                                   "latest release is not on the default branch"),
                                  ({"data": {"repository": None}}, unknown), ({"data": {"repository": {}}}, unknown),
                                  ({"data": {"repository": {"latestRelease": {"tagCommit": None}}}}, unknown),
                                  ({"errors": [{"message": "denied"}]}, unknown),
                                  ({"data": {"repository": {"latestRelease": None}}, "errors": [{"message": "partial"}]},
                                   unknown),
                                  (r.e.Failure("GitHub request failed; no success attested"), "GitHub request failed")):
            with self.subTest(response=response):
                self.github.routes["graphql"] = response
                with self.assertRaisesRegex(r.e.Failure, message):
                    self.finalize()
        self.assertEqual(self.github.posts, [])

    def test_refused_finalize_passes_on_rerun_once_corrected(self):
        self.tags("prod-2026.12.01-aaaaaaa")
        with self.assertRaisesRegex(r.e.Failure, "tag it and rerun finalize"):
            self.finalize()
        self.tags("prod-2026.12.01-aaaaaaa", "v2.6.1")
        self.latest(SHA)
        with self.assertRaisesRegex(r.e.Failure, "mark a default-branch release latest and rerun finalize"):
            self.finalize()
        self.assertEqual(self.github.posts, [])
        self.latest(MAIN_HEAD)
        self.finalize()
        self.assertEqual(len(self.receipts()), 1)


URL = "https://service.example/up"
GIT_CANDIDATE = {"delivery_profile": "service", "acceptance": ["bin/accept"], "validation": ["bin/ci"]}
GIT_DECLARED = dict(UNDECLARED, git_release={"url": URL})
GIT_NOT_DECLARED = "^Full commit and immutable artifact digest required$"
SHA256_REFUSED = "declares a git-built release"


def git_routes():
    """A service on main whose git_release was declared by reviewed PR 5, the candidate on main."""
    routes = default_routes()
    routes[f"repos/o/r/contents/.sdlc/config.json?ref={SHA}"] = contents(GIT_CANDIDATE)
    has_config(routes, MAIN_HEAD, DECL, DECL_PARENT, DECL_HEAD, DECL_MERGE_BASE, LATER)
    for sha in (MAIN_HEAD, DECL, DECL_HEAD):
        routes[f"repos/o/r/contents/.sdlc/config.json?ref={sha}"] = contents(GIT_DECLARED)
    routes[f"repos/o/r/contents/.sdlc/config.json?ref={LATER}"] = contents(dict(GIT_DECLARED, required_checks=["ci"]))
    for sha in (DECL_PARENT, DECL_MERGE_BASE):
        routes[f"repos/o/r/contents/.sdlc/config.json?ref={sha}"] = contents(UNDECLARED)
    chain(routes, (MAIN_HEAD, [DECL], "declared"), (DECL, [DECL_PARENT], "declared"), (DECL_PARENT, [], "undeclared"))
    routes[f"repos/o/r/commits/{DECL}/pulls?per_page=100&page=1"] = [pr(5, DECL_HEAD, base_sha=DECL_BASE, merge=DECL)]
    routes["repos/o/r/pulls/5/reviews?per_page=100&page=1"] = approved(DECL_HEAD)
    routes[f"repos/o/r/compare/{DECL_BASE}...{DECL_HEAD}"] = {"merge_base_commit": {"sha": DECL_MERGE_BASE}}
    return routes


def duplicate_key_policy():
    import base64
    text = '{"git_release": {"url": "%s"}, "validation": ["bin/ci"], "git_release": {"url": "%s"}}' % (URL, URL)
    return {"content": base64.b64encode(text.encode()).decode()}


class GitReleaseTests(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub(git_routes())
        self.receipts = []
        stubs = [patch.object(r.e, "api", side_effect=self.github.api),
                 patch.object(r.review, "gh", side_effect=self.github.api),
                 patch.object(r.review, "published_local_evidence"),
                 patch.object(r.e, "trusted_receipt", side_effect=lambda *a, **k: self.receipts.append(k) or "https://evidence")]
        for stub in stubs:
            stub.start()
            self.addCleanup(stub.stop)

    def nominate(self, artifact=SHA, **kwargs):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(None):
            return r.nominate("o/r", 1, SHA, artifact, [2], "Reviewer", Path(folder) / "candidate.json", **kwargs)

    def gate(self, candidate, artifact=SHA):
        self.github.routes["repos/o/r/issues/1/comments?per_page=100&page=1"] = nomination_comment(candidate)
        return r.gate("o/r", 1, SHA, artifact, "Reviewer")

    def refused(self, message, **kwargs):
        with self.assertRaisesRegex(r.e.Failure, message):
            self.nominate(**kwargs)

    def hand_written(self, **changes):
        """A nomination comment written by hand: what nominate would post, changed."""
        candidate = self.nominate()
        candidate.update(changes)
        return candidate

    def test_declared_route_is_nominated_and_gated_by_the_commit(self):
        candidate = self.nominate()
        self.assertEqual(candidate["artifact"], SHA)
        self.assertNotIn("branch", candidate)
        checked = self.gate(candidate)
        self.assertEqual(checked["git_release"], URL)
        self.assertEqual(checked["candidate"], candidate)
        self.assertEqual([k["git"] for k in self.receipts], [True])
        self.assertEqual(self.receipts[0]["artifact"], SHA)

    def test_sha256_artifact_is_refused_once_the_key_is_present(self):
        self.refused(SHA256_REFUSED, artifact=ART)
        sha256_nomination = self.hand_written(artifact=ART)
        with self.assertRaisesRegex(r.e.Failure, SHA256_REFUSED):
            self.gate(sha256_nomination, ART)
        # Presence alone decides: an invalid, null or unreviewed declaration still refuses sha256.
        for name, change in (("null", {f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}": contents(dict(UNDECLARED, git_release=None))}),
                             ("invalid", {f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}": contents(dict(UNDECLARED, git_release="yes"))}),
                             ("unreviewed", {f"repos/o/r/commits/{DECL}/pulls?per_page=100&page=1": []})):
            with self.subTest(name):
                self.github.routes = git_routes()
                self.github.routes.update(change)
                self.github.calls.clear()
                self.refused(SHA256_REFUSED, artifact=ART)
                self.assertNotIn(HISTORY, self.github.calls)

    def test_only_the_full_commit_is_a_git_artifact(self):
        for artifact in (None, "", SHA[:7], "main", "refs/heads/main", "e" * 40, SHA.upper(), SHA + "\n"):
            with self.subTest(artifact=artifact):
                self.refused("full commit sha", artifact=artifact)
        with self.assertRaisesRegex(r.e.Failure, "full commit sha"):
            r.gate("o/r", 1, SHA, SHA[:7], "Reviewer")
        # A hand-written nomination whose sha is itself short.
        short = self.hand_written(sha=SHA[:7], artifact=SHA[:7])
        self.github.routes["repos/o/r/issues/1/comments?per_page=100&page=1"] = nomination_comment(short)
        with self.assertRaisesRegex(r.e.Failure, "full commit sha"):
            r.gate("o/r", 1, SHA[:7], SHA[:7], "Reviewer")

    def test_profile_must_be_service_at_nominate_and_gate(self):
        artifact_config = dict(GIT_CANDIDATE, delivery_profile="artifact")
        candidate = self.hand_written(config_sha256=r.e.sha256(r.e.encoded(artifact_config)))
        self.github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={SHA}"] = contents(artifact_config)
        self.refused("service delivery profile")
        self.receipts.clear()
        with self.assertRaisesRegex(r.e.Failure, "service delivery profile"):
            self.gate(candidate)
        self.assertEqual(self.receipts, [])

    def test_maintenance_branch_or_transition_policy_is_refused(self):
        self.refused("git-built release cannot use", branch="2.x")
        self.refused("git-built release cannot use", policy_sha="f" * 40)
        self.refused("maintenance release cannot use a transition policy", branch="2.x", policy_sha="f" * 40)
        for change in ({"branch": "2.x"}, {"policy_sha": "f" * 40}, {"policy_sha": None}):
            candidate = self.hand_written(**change)
            self.github.calls.clear()
            with self.subTest(change=change), self.assertRaisesRegex(r.e.Failure, "git-built release cannot use"):
                self.gate(candidate)
            self.assertNotIn(f"repos/o/r/compare/{SHA}...refs/heads/2.x", self.github.calls)

    def test_gate_refuses_a_nomination_for_another_artifact(self):
        with self.assertRaisesRegex(r.e.Failure, "differs from latest nomination"):
            self.gate(self.hand_written(artifact="e" * 40))

    def test_removed_or_undeclared_route_is_refused(self):
        candidate = self.nominate()
        self.github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}"] = contents(UNDECLARED)
        with self.assertRaisesRegex(r.e.Failure, GIT_NOT_DECLARED):
            self.gate(candidate)
        # Declared only in the candidate's own policy: never read for the route.
        self.github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={SHA}"] = contents(dict(GIT_CANDIDATE, git_release={"url": URL}))
        self.github.calls.clear()
        self.refused(GIT_NOT_DECLARED)
        self.assertNotIn(f"repos/o/r/contents/.sdlc/config.json?ref={SHA}", self.github.calls)

    def test_invalid_declarations_are_refused(self):
        for value in ("https://service.example/up", [URL], {}, {"url": URL, "extra": 1}, {"url": 1},
                      {"url": "http://service.example/up"}, {"url": "https://service.example/health"},
                      {"url": "https://service.example/up?x=1"}, {"url": "https://service.example/up#x"},
                      {"url": "https://user@service.example/up"}, {"url": "https://service.example:8443/up"},
                      {"url": "https://Service.example/up"}, {"url": "https://localhost/up"},
                      {"url": "https://service.example/up/"}, {"url": "https://service.example/up\n"}):
            with self.subTest(value=value):
                self.github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}"] = contents(
                    dict(UNDECLARED, git_release=value))
                self.refused("Invalid git release declaration")

    def test_policy_that_is_not_an_object_is_refused(self):
        self.github.routes[f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}"] = contents(["git_release"])
        for artifact in (SHA, ART):
            with self.subTest(artifact=artifact):
                self.refused("not an object", artifact=artifact)

    def test_unreviewed_declaration_is_refused(self):
        for name, (message, change) in {
                "direct push": ("no merged PR association", {f"repos/o/r/commits/{DECL}/pulls?per_page=100&page=1": []}),
                "unapproved PR": ("lacks independent", {"repos/o/r/pulls/5/reviews?per_page=100&page=1": []}),
                "PR diff did not make it": ("Git release declaration was not made by its reviewed PR", {
                    f"repos/o/r/contents/.sdlc/config.json?ref={DECL_MERGE_BASE}": contents(GIT_DECLARED)}),
                "duplicate key at the head": ("duplicate key", {
                    f"repos/o/r/contents/.sdlc/config.json?ref={MAIN_HEAD}": duplicate_key_policy()}),
                "duplicate key on the walk": ("duplicate key", {
                    f"repos/o/r/contents/.sdlc/config.json?ref={DECL_PARENT}": duplicate_key_policy()}),
                "history unavailable": ("Cannot establish default branch history", {HISTORY: []})}.items():
            with self.subTest(name):
                self.github.routes = git_routes()
                self.github.routes.update(change)
                self.refused(message)

    def test_direct_push_laundered_by_a_later_reviewed_pr_is_refused(self):
        chain(self.github.routes, (MAIN_HEAD, [LATER], "later"), (LATER, [DECL], "later"),
              (DECL, [DECL_PARENT], "declared"), (DECL_PARENT, [], "undeclared"))
        self.github.routes[f"repos/o/r/commits/{LATER}/pulls?per_page=100&page=1"] = [pr(6, DECL_HEAD, base_sha=DECL_BASE, merge=LATER)]
        self.assertEqual(self.nominate()["artifact"], SHA)
        self.github.routes[f"repos/o/r/commits/{DECL}/pulls?per_page=100&page=1"] = []
        self.refused("no merged PR association")

    def test_declaration_walk_fails_closed_at_its_bound(self):
        with patch.object(r, "DECLARATION_COMMITS", 1):
            self.refused("Git release declaration history exceeds the review bound")


class GitReleaseVerificationTests(unittest.TestCase):
    """Promote, record and finalize of a git-built release, behind a passing gate."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.root = self.folder / "repo"
        self.root.mkdir()
        self.candidate = {"repo": "o/r", "issue": 1, "sha": SHA, "artifact": SHA}
        self.config = {"promotion": ['printf "%s" "$RELEASE_ARTIFACT" > artifact; printf dep-abc123 > "$RELEASE_DEPLOY_ID_FILE"'],
                       "release_verification": ["true"], "rollback": ["true"], "release_criteria": ["live"]}
        self.checked = {"candidate": self.candidate, "acceptance": "https://evidence", "config": self.config,
                        "git_release": URL}
        self.served, self.sleeps = [SHA] * 3, []
        stubs = [patch.object(r, "gate", side_effect=lambda *a: self.checked),
                 patch.object(r, "served_commit", side_effect=self.serve),
                 patch.object(r.time, "sleep", side_effect=self.sleeps.append),
                 patch.object(r.e, "clean_head", return_value=SHA),
                 patch.object(r.e, "config_at", side_effect=lambda root: self.config),
                 patch("sys.stdout", new_callable=io.StringIO)]
        for stub in stubs:
            stub.start()
            self.addCleanup(stub.stop)

    def serve(self, url):
        self.assertEqual(url, URL)
        return self.served.pop(0)

    def promote(self, resume=False):
        return r.release(self.root, "o/r", 1, SHA, SHA, "Reviewer", self.folder / "release", resume)

    def report(self, **changes):
        report = {"repo": "o/r", "sha": SHA, "artifact": SHA, "previous_artifact": "f" * 40, "recovery": "Redeploy f",
                  "deploy_id": "dep-abc123",
                  "scenarios": [{"criterion": "live", "result": "passed", "observation": "Serves the commit",
                                 "evidence": ["https://github.com/o/r/issues/1#issuecomment-1"]}]}
        report.update(changes)
        path = self.folder / "report.json"
        path.write_text(json.dumps(report))
        return path

    def record(self, **changes):
        return r.record_runbook("o/r", 1, SHA, SHA, "Reviewer", self.report(**changes), self.folder / "rec" / "release.json")

    def test_promotion_checks_the_running_commit_and_keeps_the_deploy_id(self):
        receipt = self.promote()
        self.assertEqual(receipt["state"], "verified")
        self.assertEqual(receipt["git_release"], {"url": URL, "running_commit": SHA, "deploy_id": "dep-abc123"})
        self.assertEqual((self.root / "artifact").read_text(), SHA)
        self.assertEqual(self.sleeps, [10, 10])

    def test_promotion_without_a_deploy_id_records_none(self):
        self.config["promotion"] = ["true"]
        self.assertEqual(self.promote()["git_release"], {"url": URL, "running_commit": SHA})

    def test_wrong_running_commit_leaves_the_release_unverified_until_resumed(self):
        for served, message in (([SHA[:7]], "reports commit '%s'" % SHA[:7]), ([SHA, SHA, "e" * 40], "not the accepted")):
            with self.subTest(served=served):
                self.served = list(served)
                output = self.folder / "release"
                if output.exists():
                    import shutil
                    shutil.rmtree(output)
                with self.assertRaisesRegex(r.e.Failure, message):
                    self.promote()
                saved = json.loads((output / "release.json").read_text())
                self.assertEqual(saved["state"], "release_verification")
                self.assertNotIn("git_release", saved)
        self.served = [SHA] * 3
        receipt = self.promote(resume=True)
        self.assertEqual(receipt["state"], "verified")
        self.assertEqual(receipt["git_release"]["running_commit"], SHA)

    def test_invalid_deploy_id_is_refused(self):
        for value in ("", "dep abc", "-dep", "x" * 129, "dep\nabc"):
            with self.subTest(value=value):
                self.served = [SHA] * 3
                self.config["promotion"] = [f"printf %s {json.dumps(value)} > \"$RELEASE_DEPLOY_ID_FILE\""]
                output = self.folder / "release"
                if output.exists():
                    import shutil
                    shutil.rmtree(output)
                with self.assertRaisesRegex(r.e.Failure, "Invalid deploy id"):
                    self.promote()
        for value in ("dep abc", 7, None):
            with self.subTest(report=value):
                self.served = [SHA] * 3
                with self.assertRaisesRegex(r.e.Failure, "Invalid deploy id"):
                    self.record(deploy_id=value)

    def test_deploy_id_symlink_is_refused(self):
        # A link could copy a token-shaped secret into the published receipt.
        (self.folder / "secret").write_text("token-abc123")
        self.config["promotion"] = [f'ln -s {self.folder / "secret"} "$RELEASE_DEPLOY_ID_FILE"']
        with self.assertRaisesRegex(r.e.Failure, "Symlink deploy id refused"):
            self.promote()
        self.assertNotIn("token", (self.folder / "release" / "release.json").read_text())

    def test_record_checks_the_running_commit(self):
        receipt = self.record()
        self.assertEqual(receipt["git_release"], {"url": URL, "running_commit": SHA, "deploy_id": "dep-abc123"})
        self.assertEqual(receipt["release_report"]["previous_artifact"], "f" * 40)
        self.served = [SHA] * 3
        report = json.loads(self.report().read_text())
        del report["deploy_id"]
        (self.folder / "report.json").write_text(json.dumps(report))
        receipt = r.record_runbook("o/r", 1, SHA, SHA, "Reviewer", self.folder / "report.json", self.folder / "rec2.json")
        self.assertEqual(receipt["git_release"], {"url": URL, "running_commit": SHA})
        self.served = [SHA[:7]]
        with self.assertRaisesRegex(r.e.Failure, "must send the full sha"):
            r.record_runbook("o/r", 1, SHA, SHA, "Reviewer", self.report(), self.folder / "rec3.json")
        self.assertFalse((self.folder / "rec3.json").exists())

    def test_record_refuses_reports_for_another_artifact(self):
        for artifact in (None, SHA[:7], "e" * 40, ART):
            with self.subTest(artifact=artifact), self.assertRaisesRegex(r.e.Failure, "exact repository, commit and artifact"):
                self.record(artifact=artifact)

    def finalize(self, live):
        receipt = {"candidate": self.candidate, "state": "verified", "commands": [], "release_report": json.loads(self.report().read_text())}
        if live is not None:
            receipt["git_release"] = live
        (self.folder / "release.json").write_text(json.dumps(receipt))
        posts = []
        with patch.object(r.e, "api", side_effect=lambda endpoint, payload: posts.append(payload["body"]) or {"html_url": "u"}):
            r.finalize(self.folder / "release.json", "Reviewer", True, "Released the accepted commit")
        return json.loads(posts[-1].split("\n```json\n", 1)[1].rsplit("\n```", 1)[0])

    def test_finalize_publishes_the_running_commit_check(self):
        live = {"url": URL, "running_commit": SHA, "deploy_id": "dep-abc123"}
        self.assertEqual(self.finalize(live)["git_release"], live)

    def test_finalize_refuses_without_a_matching_check(self):
        for live in (None, "checked", {"url": URL, "running_commit": "e" * 40}, {"url": "https://other.example/up", "running_commit": SHA},
                     {"url": URL, "running_commit": SHA, "note": "manual"}, {"url": URL, "running_commit": SHA, "deploy_id": "bad id"}):
            with self.subTest(live=live), self.assertRaises(r.e.Failure):
                self.finalize(live)


class RunningCommitReaderTests(unittest.TestCase):
    """The HTTP reader against a loopback server; nothing leaves the machine."""

    def serve(self, status, headers):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.requests.append((self.headers.get("Cache-Control"), self.headers.get("User-Agent")))
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_port}/up"

    def test_one_full_sha_header_on_200_is_read(self):
        server, url = self.serve(200, [("x-release-commit", SHA)])
        self.assertEqual(r.served_commit(url), SHA)
        # A named agent, never urllib's default, which Cloudflare's browser check answers with 403.
        self.assertEqual(server.requests, [("no-cache", f"sdlc-release/{r.review.VERSION}")])

    def test_other_answers_are_refused(self):
        target, target_url = self.serve(200, [("x-release-commit", SHA)])
        for status, headers, message in ((200, [], "0 x-release-commit headers"),
                                         (200, [("x-release-commit", SHA), ("x-release-commit", SHA)], "2 x-release-commit"),
                                         (204, [("x-release-commit", SHA)], "answered 204"),
                                         (500, [("x-release-commit", SHA)], "answered 500"),
                                         (302, [("Location", target_url)], "answered 302")):
            with self.subTest(status=status, headers=headers):
                _, url = self.serve(status, headers)
                with self.assertRaisesRegex(r.e.Failure, message):
                    r.served_commit(url)
        self.assertEqual(target.requests, [])

    def test_malformed_answer_is_refused(self):
        import socket
        import threading
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)

        def answer():
            connection, _ = listener.accept()
            with connection:
                connection.recv(4096)
                connection.sendall(b"HELLO\r\n\r\n")
        threading.Thread(target=answer, daemon=True).start()
        with self.assertRaisesRegex(r.e.Failure, "Cannot read the running commit"):
            r.served_commit(f"http://127.0.0.1:{listener.getsockname()[1]}/up")

    def test_unreachable_service_is_refused(self):
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaisesRegex(r.e.Failure, "Cannot read the running commit"):
            r.served_commit(f"http://127.0.0.1:{port}/up")


# The sticky git_release rule (#52), over real git repositories built object by object.
GIT_RETIRED = dict(UNDECLARED, git_release_retired={"issue": 52})
GIT_REDECLARED = dict(GIT_RETIRED, git_release={"url": URL})
STICKY = "has declared a git-built release; a sha256 artifact needs a reviewed retirement"
UNREADABLE = "Cannot read the default branch's history"


def plain_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def run_git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=plain_env(), check=True, capture_output=True, text=True).stdout.strip()


def raw(policy):
    return policy if isinstance(policy, bytes) else json.dumps(policy).encode()


class Fixture:
    """A git repository written object by object, with fixed contents so its ids are stable."""

    def __init__(self, path, object_format="sha1"):
        self.path, self.count = Path(path), 0
        self.path.mkdir(parents=True)
        run_git(self.path, "init", "-q", f"--object-format={object_format}")
        run_git(self.path, "symbolic-ref", "HEAD", "refs/heads/main")

    def object_path(self, oid):
        return self.path / ".git/objects" / oid[:2] / oid[2:]

    def put(self, kind, body):
        data = f"{kind} {len(body)}\0".encode() + body
        oid = hashlib.sha1(data).hexdigest()
        self.object_path(oid).parent.mkdir(exist_ok=True)
        self.object_path(oid).write_bytes(zlib.compress(data))
        return oid

    def forge(self, oid, kind, body):
        """Other content under an existing id, as a tampered object store or alternate would hold."""
        self.object_path(oid).write_bytes(zlib.compress(f"{kind} {len(body)}\0".encode() + body))

    def blob(self, data):
        return self.put("blob", data)

    def tree(self, *entries):
        return self.put("tree", b"".join(mode + b" " + name + b"\0" + bytes.fromhex(oid) for mode, name, oid in entries))

    def folder(self, policy, mode=b"100644"):
        return self.tree((mode, b"config.json", self.blob(raw(policy))))

    def root(self, policy, sdlc_mode=b"40000", config_mode=b"100644"):
        readme = (b"100644", b"README.md", self.blob(b"app\n"))
        if policy is None:
            return self.tree(readme)
        return self.tree((sdlc_mode, b".sdlc", self.folder(policy, config_mode)), readme)

    def commit(self, policy, *parents, tree=None, message=None, header=b""):
        self.count += 1
        when = 1700000000 + self.count
        lines = [f"tree {tree or self.root(policy)}"] + [f"parent {p}" for p in parents] + [
            f"author A <a@example.com> {when} +0000", f"committer A <a@example.com> {when} +0000"]
        body = ("\n".join(lines) + "\n").encode() + header + f"\n{message or f'change {self.count}'}\n".encode()
        return self.put("commit", body)

    def main(self, sha):
        run_git(self.path, "update-ref", "refs/heads/main", sha)
        return sha


def checked_history(root, head, policy=UNDECLARED):
    with patch.object(r, "LocalHistory", REAL_HISTORY):
        r.retirement("o/r", "main", head, policy, root)


@unittest.skipIf(REAL_HISTORY is None, "no local history before #52")
class StickyHistoryTests(unittest.TestCase):
    """Declared, then removed by a direct push, then a new commit: the case #52 found."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.repo = f = Fixture(self.folder / "repo")
        self.before = f.commit(UNDECLARED)
        self.declared = f.commit(GIT_DECLARED, self.before)
        self.removed = f.commit(UNDECLARED, self.declared)
        self.head = f.main(f.commit(UNDECLARED, self.removed))

    def check(self, head=None, root=None, policy=UNDECLARED):
        checked_history(root or self.repo.path, head or self.head, policy)

    def refused(self, message, **kwargs):
        with self.assertRaisesRegex(r.e.Failure, message):
            self.check(**kwargs)

    def clone(self, *args):
        target = self.folder / f"clone-{len(list(self.folder.iterdir()))}"
        run_git(self.folder, "-c", "protocol.file.allow=always", "clone", "-q", *args, f"file://{self.repo.path}", str(target))
        return target

    def test_removal_then_a_new_commit_is_refused(self):
        self.refused(STICKY)

    def test_never_declared_history_passes(self):
        f = Fixture(self.folder / "plain")
        self.check(head=f.commit(UNDECLARED, f.commit(UNDECLARED)), root=f.path)

    def test_a_pushed_merge_rerouting_first_parents_is_refused(self):
        # A fast-forward push: first parent from before the declaration, the old head second.
        other = self.repo.commit(UNDECLARED, self.before)
        self.refused(STICKY, head=self.repo.commit(UNDECLARED, other, self.head))

    def test_what_counts_as_a_declaration(self):
        declaring = {"null": {"git_release": None}, "invalid value": {"git_release": "yes"},
                     "duplicate key": b'{"git_release": 1, "validation": [], "git_release": 2}',
                     "escaped key": b'{"git\\u005frelease": {}}',
                     "UTF-8 byte-order mark": b'\xef\xbb\xbf{"git_release": {}}',
                     "UTF-16": '{"git_release": {}}'.encode("utf-16"),
                     "UTF-16LE without a byte-order mark": '{"git_release": {}}'.encode("utf-16-le")}
        silent = {"nested": {"other": {"git_release": {}}}, "invalid JSON": b'{"git_release": ',
                  "list": b'["git_release"]', "string": b'"git_release"', "no policy": None}
        for name, policy in list(declaring.items()) + list(silent.items()):
            with self.subTest(name):
                head = self.repo.commit(UNDECLARED, self.repo.commit(policy, self.before))
                if name in declaring:
                    self.refused(STICKY, head=head)
                else:
                    self.check(head=head)

    def test_the_shared_parse_accepts_what_the_api_reader_accepts(self):
        for text in (b'\xef\xbb\xbf{"git_release": {}}', '{"git_release": {}}'.encode("utf-16")):
            with self.subTest(text=text), patch.object(r.e, "api", side_effect=FakeGitHub({
                    "repos/o/r/git/trees/x": {"tree": [{"path": ".sdlc", "type": "tree", "sha": "p"}]},
                    "repos/o/r/git/trees/p": {"tree": [{"path": "config.json"}]},
                    "repos/o/r/contents/.sdlc/config.json?ref=x": {"content": __import__("base64").b64encode(text).decode()}}).api):
                self.assertIn("git_release", r.policy_at("o/r", "x"))

    def test_commit_parents_come_from_the_header_only(self):
        f = self.repo
        # A message naming the declaring commit as a parent adds nothing.
        self.check(head=f.commit(UNDECLARED, self.before, message=f"Revert\n\nparent {self.declared}\n"))
        signature = f"gpgsig -----BEGIN PGP SIGNATURE-----\n parent {self.declared}\n -----END PGP SIGNATURE-----\n".encode()
        self.check(head=f.commit(UNDECLARED, self.before, header=signature))
        self.refused(STICKY, head=f.commit(UNDECLARED, self.declared, header=signature))

    def test_malformed_commits_are_refused(self):
        f = self.repo
        when = "A <a@example.com> 1700000000 +0000"
        for name, body in (
                ("no tree", f"author {when}\ncommitter {when}\n\nx\n"),
                ("parent after author", f"tree {f.root(UNDECLARED)}\nauthor {when}\nparent {self.declared}\ncommitter {when}\n\nx\n"),
                ("short parent", f"tree {f.root(UNDECLARED)}\nparent {self.declared[:7]}\nauthor {when}\n\nx\n"),
                ("second tree", f"tree {f.root(UNDECLARED)}\nparent {self.before}\ntree {f.root(None)}\nauthor {when}\n\nx\n")):
            with self.subTest(name):
                self.refused("malformed commit", head=f.put("commit", body.encode()))

    def test_unexpected_trees_are_refused(self):
        f = self.repo
        readme = (b"100644", b"README.md", f.blob(b"app\n"))
        folder = f.folder(UNDECLARED)
        config = f.blob(raw(UNDECLARED))
        for name, tree, message in (
                ("repeated .sdlc", f.tree((b"40000", b".sdlc", folder), (b"40000", b".sdlc", f.folder(GIT_DECLARED)), readme),
                 "repeated .sdlc"),
                ("repeated config.json", f.tree((b"40000", b".sdlc", f.tree((b"100644", b"config.json", config),
                                                                          (b"100644", b"config.json", config)))), "repeated config.json"),
                ("truncated", f.put("tree", b"100644 README.md\0" + b"\x01" * 5), "truncated tree"),
                (".sdlc is a file", f.root(UNDECLARED, sdlc_mode=b"100644"), ".sdlc is not a folder"),
                ("config.json is a symlink", f.root(UNDECLARED, config_mode=b"120000"), "not a regular file"),
                ("config.json is a submodule", f.root(UNDECLARED, config_mode=b"160000"), "not a regular file")):
            with self.subTest(name):
                self.refused(message, head=f.commit(None, self.before, tree=tree))
        # Modes git reads as a folder and a regular file, old git's included, are read.
        for sdlc_mode, config_mode in ((b"40000", b"100755"), (b"040000", b"100644"), (b"40000", b"100664")):
            with self.subTest(sdlc_mode=sdlc_mode, config_mode=config_mode):
                self.check(head=f.commit(None, self.before, tree=f.root(UNDECLARED, sdlc_mode, config_mode)))
                self.refused(STICKY, head=f.commit(None, self.declared, tree=f.root(GIT_DECLARED, sdlc_mode, config_mode)))

    def test_an_unreadable_old_commit_always_refuses(self):
        # Read in a fixed order: never "declared" on one run and "unreadable" on the next.
        f = self.repo
        odd = f.commit(None, tree=f.root(UNDECLARED, sdlc_mode=b"100644"))
        head = f.commit(UNDECLARED, f.commit(GIT_DECLARED, odd))
        self.refused(".sdlc is not a folder", head=head)

    def test_policy_files_beyond_the_parsers_limits_refuse(self):
        # Nesting near the recursion limit parses at #48's call depth but not at the walk's.
        deep = b'{"git_release": {"url": "%s"}, "pad": ' % URL.encode() + b"[" * 2000 + b"]" * 2000 + b"}"
        self.refused("too large or deep", head=self.repo.commit(UNDECLARED, self.repo.commit(deep, self.before)))
        # Newer Pythons refuse integers over 4300 digits with ValueError; that must not read as undeclared.
        with patch.object(r, "parse_policy", side_effect=ValueError("Exceeds the limit (4300 digits)")):
            self.refused("too large or deep")

    def test_incomplete_clones_fail_closed(self):
        self.repo.main(self.head)
        run_git(self.repo.path, "config", "uploadpack.allowFilter", "true")
        for name, args, reason in (("shallow", ["--depth", "1"], "shallow clone"),
                                   ("blob:none", ["--filter=blob:none", "--no-checkout"], "partial clone"),
                                   ("tree:0", ["--filter=tree:0", "--no-checkout"], "partial clone")):
            with self.subTest(name):
                self.refused(f"{UNREADABLE} .*\\({reason}\\)", root=self.clone(*args))

    def test_a_graft_file_fails_closed(self):
        (self.repo.path / ".git/info").mkdir(exist_ok=True)
        (self.repo.path / ".git/info/grafts").write_text(f"{self.removed} {self.before}\n")
        self.refused(r"\(graft file\)")

    def test_missing_objects_fail_closed(self):
        f = self.repo
        for name, oid in (("parent commit", self.before), ("policy blob", f.blob(raw(GIT_DECLARED))),
                          (".sdlc tree", f.folder(GIT_DECLARED)), ("root tree", f.root(GIT_DECLARED))):
            with self.subTest(name):
                saved = f.object_path(oid).read_bytes()
                f.object_path(oid).unlink()
                try:
                    self.refused(f"missing object {oid}")
                finally:
                    f.object_path(oid).write_bytes(saved)

    def test_an_alternate_that_lost_objects_fails_closed(self):
        shared = self.folder / "shared"
        run_git(self.folder, "clone", "-q", "--shared", "--no-checkout", str(self.repo.path), str(shared))
        self.assertTrue((shared / ".git/objects/info/alternates").exists())
        self.repo.object_path(self.repo.blob(raw(GIT_DECLARED))).unlink()
        self.refused("missing object", root=shared)

    def test_forged_objects_fail_closed(self):
        f = self.repo
        # The removal commit rewritten to skip the declaring commit; the declaring policy rewritten as undeclared.
        skipping = f"tree {f.root(UNDECLARED)}\nparent {self.before}\nauthor A <a@example.com> 1 +0000\n\nx\n".encode()
        for name, oid, kind, body in (("commit", self.removed, "commit", skipping),
                                      ("blob", f.blob(raw(GIT_DECLARED)), "blob", raw(UNDECLARED))):
            with self.subTest(name):
                saved = f.object_path(oid).read_bytes()
                f.forge(oid, kind, body)
                try:
                    self.refused(f"hash mismatch on object {oid}")
                finally:
                    f.object_path(oid).write_bytes(saved)

    def test_the_head_must_be_a_commit_the_clone_has(self):
        self.refused(f"lacks the default branch head {'e' * 40}; fetch it", head="e" * 40)
        self.refused("unexpected object", head=self.repo.blob(raw(UNDECLARED)))

    def test_other_clones_and_folders_fail_closed(self):
        sha256 = Fixture(self.folder / "sha256", object_format="sha256")
        self.refused(r"\(object format sha256\)", root=sha256.path)
        empty = self.folder / "empty"
        empty.mkdir()
        for root in (empty, self.folder / "absent"):
            with self.subTest(root=root):
                self.refused(r"\(not a git clone\)", root=root)

    def test_replace_refs_do_not_change_parents(self):
        run_git(self.repo.path, "replace", self.removed, self.before)
        self.refused(STICKY)

    def test_git_environment_is_ignored(self):
        other = Fixture(self.folder / "other")
        other.main(other.commit(UNDECLARED))
        (self.folder / "objects").mkdir()
        # Each would make git answer from another object store if it reached git.
        for name, value in (("GIT_DIR", str(other.path / ".git")), ("GIT_OBJECT_DIRECTORY", str(self.folder / "objects"))):
            with self.subTest(name), patch.dict(os.environ, {name: value}):
                self.refused(STICKY)


@unittest.skipIf(REAL_HISTORY is None, "no retirement before #52")
class RetirementTests(unittest.TestCase):
    """A retirement through the API's first-parent walk and a real local history."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = f = Fixture(Path(self.temp.name) / "repo")
        self.before = f.commit(UNDECLARED)
        self.declared = f.commit(GIT_DECLARED, self.before)
        self.github = FakeGitHub({"repos/o/r/collaborators/Reviewer/permission": {"permission": "write"}})
        self.policies = {self.before: UNDECLARED, self.declared: GIT_DECLARED}
        self.steps = [(self.declared, [self.before])]
        stubs = [patch.object(r.e, "api", side_effect=self.github.api),
                 patch.object(r.review, "gh", side_effect=self.github.api),
                 patch.object(r.review, "published_local_evidence")]
        for stub in stubs:
            stub.start()
            self.addCleanup(stub.stop)

    def land(self, policy, *parents, pushed=False, head=None):
        """A commit on main, newest first in the walk; reviewed by its own PR unless pushed."""
        sha = self.repo.commit(policy, *parents)
        self.policies[sha] = policy
        self.steps.insert(0, (sha, list(parents)))
        if pushed:
            self.github.routes[f"repos/o/r/commits/{sha}/pulls?per_page=100&page=1"] = []
        else:
            self.reviewed(sha, head, policy)
        return sha

    def reviewed(self, sha, head=None, policy=None):
        name = hashlib.sha1(sha.encode()).hexdigest()
        head, base, merge_base = head or name, name[::-1], name[1:] + name[0]
        parent_policy = self.policies[self.steps[1][0]] if len(self.steps) > 1 else UNDECLARED
        self.policies.setdefault(head, policy)
        self.policies[merge_base] = parent_policy
        self.github.routes[f"repos/o/r/commits/{sha}/pulls?per_page=100&page=1"] = [pr(len(self.steps), head, base_sha=base, merge=sha)]
        self.github.routes[f"repos/o/r/pulls/{len(self.steps)}/reviews?per_page=100&page=1"] = approved(head)
        self.github.routes[f"repos/o/r/compare/{base}...{head}"] = {"merge_base_commit": {"sha": merge_base}}

    def check(self, policy=None):
        head = self.steps[0][0]
        routes = self.github.routes
        routes[f"repos/o/r/commits?sha={head}&per_page=100"] = [
            {"sha": sha, "parents": [{"sha": p} for p in parents],
             "commit": {"tree": {"sha": f"root-{sha}"}, "committer": {"name": "GitHub", "email": "noreply@github.com"},
                        "verification": {"verified": True}}} for sha, parents in self.steps]
        for sha, value in self.policies.items():
            folder = "policy-" + hashlib.sha1(raw(value)).hexdigest()
            routes[f"repos/o/r/git/trees/root-{sha}"] = routes[f"repos/o/r/git/trees/{sha}"] = {
                "tree": [{"path": ".sdlc", "type": "tree", "sha": folder}]}
            routes[f"repos/o/r/git/trees/{folder}"] = {"tree": [{"path": "config.json"}]}
            routes[f"repos/o/r/contents/.sdlc/config.json?ref={sha}"] = contents(value)
        checked_history(self.repo.path, head, self.policies[head] if policy is None else policy)

    def refused(self, message, **kwargs):
        with self.assertRaisesRegex(r.e.Failure, message):
            self.check(**kwargs)

    def test_retirement_in_one_squash_or_rebase_commit_passes(self):
        self.land(GIT_RETIRED, self.declared)
        self.check()
        self.land(dict(GIT_RETIRED, validation=["bin/ci", "bin/more"]), self.steps[0][0])
        self.check()

    def test_retirement_by_a_merge_commit_passes(self):
        branch = self.repo.commit(GIT_RETIRED, self.declared)
        self.land(GIT_RETIRED, self.declared, branch, head=branch)
        self.check()

    def test_retirement_split_over_two_rebased_commits_is_refused(self):
        removal = self.land(UNDECLARED, self.declared)
        self.land(GIT_RETIRED, removal)
        self.refused(f"^{r.SAME_COMMIT}$")

    def test_retirement_added_without_the_removal_is_refused(self):
        added = self.land(dict(GIT_DECLARED, git_release_retired={"issue": 52}), self.declared)
        self.land(GIT_RETIRED, added, pushed=True)
        self.refused(f"^{r.SAME_COMMIT}$")

    def test_reviewed_retirement_merged_after_a_pushed_removal_is_refused(self):
        # Code review round 1: the merge's second parent declares, its first (the pushed removal) doesn't.
        removal = self.land(UNDECLARED, self.declared, pushed=True)
        branch = self.repo.commit(dict(GIT_DECLARED, git_release_retired={"issue": 52}), self.declared, message="retire")
        self.land(GIT_RETIRED, removal, branch, head=branch)
        self.refused(f"^{r.SAME_COMMIT}$")

    def test_a_branch_forked_before_the_retirement_and_merged_after_passes(self):
        retired = self.land(GIT_RETIRED, self.declared)
        branch = self.repo.commit(GIT_DECLARED, self.declared, message="feature")
        self.land(GIT_RETIRED, retired, branch, head=branch)
        self.check()

    def test_declaring_again_after_the_retirement_is_refused(self):
        retired = self.land(GIT_RETIRED, self.declared)
        branch = self.repo.commit(GIT_DECLARED, self.declared, message="feature")
        orphan = self.repo.commit(GIT_DECLARED, message="orphan")
        for name, kept in (("merge resolved to keep it", lambda: self.land(GIT_REDECLARED, retired, branch, head=branch)),
                           ("added back", lambda: self.land(GIT_REDECLARED, retired)),
                           ("orphan branch merged", lambda: self.land(GIT_RETIRED, retired, orphan, head=orphan))):
            with self.subTest(name):
                self.steps = [s for s in self.steps if s[0] in (retired, self.declared)]
                again = kept()
                if name != "orphan branch merged":
                    self.land(GIT_RETIRED, again, pushed=True)
                self.refused("declared again after its retirement")

    def test_unreviewed_retirement_is_refused(self):
        self.land(GIT_RETIRED, self.declared, pushed=True)
        self.refused("no merged PR association")
        # Laundered by a later reviewed PR changing another key: the walk still lands on the push.
        self.land(dict(GIT_RETIRED, validation=["bin/ci", "bin/more"]), self.steps[0][0])
        self.refused("no merged PR association")

    def test_invalid_retirements_are_refused_before_any_request(self):
        retired = self.land(GIT_RETIRED, self.declared)
        for value in ({"issue": 0}, {"issue": -1}, {"issue": True}, {"issue": "52"}, {"issue": 52.0},
                      {"issue": 52, "reason": "x"}, {}, [52], 52, None, "52"):
            with self.subTest(value=value):
                self.github.calls.clear()
                self.refused("^Invalid git release retirement$", policy=dict(UNDECLARED, git_release_retired=value))
                self.assertEqual(self.github.calls, [])
        self.assertTrue(retired)

    def test_retirement_in_a_history_that_never_declared_is_refused(self):
        f = Fixture(Path(self.temp.name) / "plain")
        with self.assertRaisesRegex(r.e.Failure, "never declared"):
            checked_history(f.path, f.commit(GIT_RETIRED, f.commit(UNDECLARED)), GIT_RETIRED)

    def test_head_policy_with_a_duplicate_key_or_the_declaration_is_refused(self):
        retired = self.land(GIT_RETIRED, self.declared)
        self.check()
        duplicate = b'{"git_release_retired": {"issue": 52}, "git_release_retired": {"issue": 52}}'
        for policy, message in ((duplicate, "duplicate key"), (GIT_REDECLARED, "declares a git-built release")):
            with self.subTest(message=message):
                routes = self.github.routes
                routes["repos/o/r"] = {"default_branch": "main"}
                routes["repos/o/r/commits/main"] = {"sha": retired}
                routes[f"repos/o/r/contents/.sdlc/config.json?ref={retired}"] = {
                    "content": __import__("base64").b64encode(raw(policy)).decode()}
                with patch.object(r, "LocalHistory", REAL_HISTORY), self.assertRaisesRegex(r.e.Failure, message):
                    r.release_route("o/r", self.before, ART, self.repo.path)


def real_routes(candidate, head):
    """default_routes() for a real fixture: the candidate and main's head named by their real ids."""
    return json.loads(json.dumps(default_routes()).replace(SHA, candidate).replace(MAIN_HEAD, head))


def real_calls(calls, candidate, head):
    return [c.replace(SHA, candidate).replace(MAIN_HEAD, head) for c in calls]


@contextlib.contextmanager
def inside(folder):
    """Run from a clone, as a maintainer does, with no --root."""
    here = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(here)


class RealHistoryReleaseTests(unittest.TestCase):
    """nominate, gate and record against a real clone; the never-declared case also runs on main's tool."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Fixture(Path(self.temp.name) / "repo")
        self.real = patch.object(r, "LocalHistory", REAL_HISTORY) if REAL_HISTORY else contextlib.nullcontext()

    def nominate(self, github, candidate, **kwargs):
        with self.real, inside(self.repo.path), tempfile.TemporaryDirectory() as folder, \
             patch.object(r.e, "api", side_effect=github.api), patch.object(r.review, "gh", side_effect=github.api), \
             contextlib.redirect_stdout(None):
            return r.nominate("o/r", 1, candidate, ART, [2], "Reviewer", Path(folder) / "candidate.json", **kwargs)

    def gate(self, github, candidate, nomination):
        github.routes["repos/o/r/issues/1/comments?per_page=100&page=1"] = nomination_comment(nomination)
        with self.real, inside(self.repo.path), patch.object(r.review, "gh", side_effect=github.api), \
             patch.multiple(r.e, api=github.api, trusted_receipt=lambda *a, **k: "https://evidence"):
            return r.gate("o/r", 1, candidate, ART, "Reviewer")

    def test_never_declared_repository_makes_mains_calls(self):
        f = self.repo
        candidate = f.commit(UNDECLARED)
        head = f.main(f.commit(UNDECLARED, candidate))
        github = FakeGitHub(real_routes(candidate, head))
        nomination = self.nominate(github, candidate)
        self.assertEqual(github.calls, real_calls(DEFAULT_NOMINATE_CALLS, candidate, head))
        github.calls.clear()
        self.gate(github, candidate, nomination)
        self.assertEqual(github.calls, real_calls(DEFAULT_GATE_CALLS, candidate, head))
        github.calls.clear()
        with self.real, inside(f.path), tempfile.TemporaryDirectory() as folder, \
             patch.object(r.review, "gh", side_effect=github.api), \
             patch.multiple(r.e, api=github.api, trusted_receipt=lambda *a, **k: "https://evidence", report_passes=lambda *a: True), \
             contextlib.redirect_stdout(None):
            report = Path(folder) / "report.json"
            report.write_text(json.dumps({"previous_artifact": "initial release", "recovery": "Redeploy"}))
            r.record_runbook("o/r", 1, candidate, ART, "Reviewer", report, Path(folder) / "release.json")
        self.assertEqual(github.calls, real_calls(DEFAULT_GATE_CALLS, candidate, head))

    @unittest.skipIf(REAL_HISTORY is None, "no local history before #52")
    def test_the_local_read_makes_no_request(self):
        f = self.repo
        candidate = f.commit(UNDECLARED)
        head = f.main(f.commit(UNDECLARED, candidate))
        github = FakeGitHub(real_routes(candidate, head))
        retirement = r.retirement

        def counted(*args):
            before = len(github.calls)
            retirement(*args)
            self.assertEqual(len(github.calls), before)
        with patch.object(r, "retirement", side_effect=counted) as check:
            self.nominate(github, candidate)
        check.assert_called_once()

    def test_a_feature_branch_candidate_keeps_todays_refusal(self):
        f = self.repo
        base = f.commit(UNDECLARED)
        head = f.main(f.commit(UNDECLARED, base))
        feature = f.commit(UNDECLARED, base, message="feature")
        routes = real_routes(feature, head)
        routes[f"repos/o/r/compare/{feature}...main"] = {"status": "diverged"}
        with self.assertRaisesRegex(r.e.Failure, "^Release candidate must be on the default branch$"):
            self.nominate(FakeGitHub(routes), feature)

    def declared_then_removed(self):
        f = self.repo
        self.before = f.commit(UNDECLARED)
        self.removed = f.commit(UNDECLARED, f.commit(GIT_DECLARED, self.before))
        return f.main(f.commit(UNDECLARED, self.removed))

    def test_removal_rollback_and_maintenance_candidates_are_refused(self):
        head = self.declared_then_removed()
        for name, candidate, kwargs in (("new candidate after the removal", self.removed, {}),
                                        ("rollback to before the declaration", self.before, {}),
                                        ("maintenance branch", self.before, {"branch": "2.x"})):
            with self.subTest(name):
                github = FakeGitHub(real_routes(candidate, head))
                with self.assertRaisesRegex(r.e.Failure, STICKY):
                    self.nominate(github, candidate, **kwargs)
                nomination = {"repo": "o/r", "issue": 1, "sha": candidate, "artifact": ART}
                with self.assertRaisesRegex(r.e.Failure, STICKY):
                    self.gate(github, candidate, nomination)

    @unittest.skipIf(REAL_HISTORY is None, "no --root before #52")
    def test_root_names_the_clone_wherever_the_tool_runs(self):
        head = self.declared_then_removed()
        github = FakeGitHub(real_routes(self.before, head))
        github.routes["repos/o/r/issues/1/comments?per_page=100&page=1"] = nomination_comment(
            {"repo": "o/r", "issue": 1, "sha": self.before, "artifact": ART})
        elsewhere = Path(self.temp.name) / "elsewhere"
        elsewhere.mkdir()
        with patch.object(r, "LocalHistory", REAL_HISTORY), inside(elsewhere), \
             patch.object(r.e, "api", side_effect=github.api), tempfile.TemporaryDirectory() as folder:
            for name, command in (
                    ("nominate", lambda: r.nominate("o/r", 1, self.before, ART, [2], "Reviewer", Path(folder) / "c.json",
                                                    root=self.repo.path)),
                    ("gate", lambda: r.gate("o/r", 1, self.before, ART, "Reviewer", self.repo.path))):
                with self.subTest(name), self.assertRaisesRegex(r.e.Failure, STICKY):
                    command()

    @unittest.skipIf(REAL_HISTORY is None, "no retirement before #52")
    def test_a_reviewed_retirement_allows_nominate_and_gate(self):
        f = self.repo
        before = f.commit(UNDECLARED)
        declared = f.commit(GIT_DECLARED, before)
        head = f.main(f.commit(GIT_RETIRED, declared))
        routes = real_routes(before, head)
        routes[f"repos/o/r/contents/.sdlc/config.json?ref={head}"] = contents(GIT_RETIRED)
        routes[f"repos/o/r/commits?sha={head}&per_page=100"] = [
            {"sha": sha, "parents": [{"sha": p} for p in parents], "commit": {"tree": {"sha": f"root-{sha}"},
             "committer": {"email": "noreply@github.com"}, "verification": {"verified": True}}}
            for sha, parents in ((head, [declared]), (declared, [before]))]
        for sha, value in ((head, GIT_RETIRED), (declared, GIT_DECLARED), ("e" * 40, GIT_RETIRED), ("f" * 40, GIT_DECLARED)):
            routes[f"repos/o/r/git/trees/root-{sha}"] = routes[f"repos/o/r/git/trees/{sha}"] = {
                "tree": [{"path": ".sdlc", "type": "tree", "sha": f"policy-{sha}"}]}
            routes[f"repos/o/r/git/trees/policy-{sha}"] = {"tree": [{"path": "config.json"}]}
            routes[f"repos/o/r/contents/.sdlc/config.json?ref={sha}"] = contents(value)
        routes[f"repos/o/r/commits/{head}/pulls?per_page=100&page=1"] = [pr(9, "e" * 40, base_sha="1" * 40, merge=head)]
        routes["repos/o/r/pulls/9/reviews?per_page=100&page=1"] = approved("e" * 40)
        routes[f"repos/o/r/compare/{'1' * 40}...{'e' * 40}"] = {"merge_base_commit": {"sha": "f" * 40}}
        github = FakeGitHub(routes)
        with patch.object(r.review, "published_local_evidence"):
            nomination = self.nominate(github, before)
            self.assertEqual(self.gate(github, before, nomination)["candidate"], nomination)
            # record gates the same way (promote and finalize pass --root to gate too: HistoryRootTests).
            with self.real, tempfile.TemporaryDirectory() as folder, patch.object(r.review, "gh", side_effect=github.api), \
                 patch.multiple(r.e, api=github.api, trusted_receipt=lambda *a, **k: "https://evidence",
                                report_passes=lambda *a: True), contextlib.redirect_stdout(None):
                report = Path(folder) / "report.json"
                report.write_text(json.dumps({"previous_artifact": "initial release", "recovery": "Redeploy"}))
                receipt = r.record_runbook("o/r", 1, before, ART, "Reviewer", report, Path(folder) / "release.json",
                                           self.repo.path)
            self.assertEqual(receipt["candidate"], nomination)


@unittest.skipIf(REAL_HISTORY is None, "no --root before #52")
class HistoryRootTests(unittest.TestCase):
    """Every command that gates reads the history from --root."""

    def test_each_command_gates_with_its_root(self):
        root = Path("/clone")
        roots = []

        def gate(*args):
            roots.append(args[5])
            raise r.e.Failure("stop")
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "gate", side_effect=gate):
            receipt = Path(folder) / "release.json"
            receipt.write_text(json.dumps({"candidate": {"repo": "o/r", "issue": 1, "sha": SHA, "artifact": ART},
                                           "state": "verified", "commands": [{"phase": "release_verification"}]}))
            for call in (lambda: r.release(root, "o/r", 1, SHA, ART, "Reviewer", Path(folder) / "out"),
                         lambda: r.record_runbook("o/r", 1, SHA, ART, "Reviewer", receipt, Path(folder) / "x", root),
                         lambda: r.finalize(receipt, "Reviewer", True, "Released", root=root)):
                with self.assertRaisesRegex(r.e.Failure, "^stop$"):
                    call()
        self.assertEqual(roots, [root] * 3)

    def test_the_command_line_passes_root(self):
        common = ["--repo", "o/r", "--issue", "1", "--sha", SHA, "--artifact", ART, "--expected-actor", "Reviewer"]
        for argv, name, position in (
                (["nominate", *common, "--pr", "2", "--output", "c.json"], "nominate", 9),
                (["gate", *common], "gate", 5),
                (["record", *common, "--report", "r.json", "--output", "o.json"], "record_runbook", 7),
                (["finalize", "--receipt", "x.json", "--expected-actor", "Reviewer", "--summary", "s"], "finalize", 5)):
            with self.subTest(name), patch.object(sys, "argv", ["tool", *argv, "--root", "/clone"]), \
                 patch.object(r, name) as command, contextlib.redirect_stdout(io.StringIO()):
                command.return_value = {}
                self.assertEqual(r.main(), 0)
                self.assertEqual(command.call_args.args[position], Path("/clone"))


if __name__ == "__main__":
    unittest.main()
