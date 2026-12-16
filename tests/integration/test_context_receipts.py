"""Exercita o consumidor e a CLI com ZIPs locais, sem publicar Skills."""
import io
import json
import random
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from itertools import product
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from lia_agenthub.__main__ import main
from lia_agenthub.adapters import skill_consumer as consumer
from lia_agenthub.domain.context_receipts import (
    ContextOrigin, ContextReceipts, ReceiptConflict, parse_batch, verify_receipt,
)
from lia_agenthub.domain.integrity import tree_hash
from lia_agenthub.domain.output_envelope import (
    EnvelopeBudgetExceeded, InvalidReceiptBatch, build_envelope,
    build_envelope_from_bytes, render_json, render_text,
)


GUIDE = "references/guia.md"
REGION = "ação → fim\r\n"
BODY = "título\r\n" + REGION + "última linha"


def recompute(receipt, **changes):
    """Simula edição externa com ref consistente sem usar o emissor do Hub."""
    fields = {**receipt, **changes}
    del fields["ref"]
    data = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    return {**fields, "ref": sha256(data).hexdigest()}


class TestContextReceipts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lock = self.root / "lock.json"
        self.package = self.root / "skill.zip"
        self.skill = f"urn:lia:cap:{UUID(int=123)}"
        self.run_id = UUID(int=456)
        self.receipts = ContextReceipts(self.run_id)
        self.pack(BODY, 1)

    def pack(self, body, revision):
        files = {"SKILL.md": b"Base", GUIDE: body.encode()}
        hashes = {name: sha256(data).hexdigest() for name, data in files.items()}
        tree = tree_hash(hashes)
        manifest = {
            "formatVersion": 1, "type": "agent-skill", "id": "demo", "version": "1",
            "hashes": {"treeHash": tree},
            "payload": {"root": "payload/", "files": [
                {"path": path, "size": len(data), "sha256": hashes[path]}
                for path, data in files.items()
            ]},
        }
        provenance = {"source": {"upstream": f"{self.skill}:{revision}"}}
        with zipfile.ZipFile(self.package, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(zipfile.ZipInfo("manifest.json"), json.dumps(manifest))
            archive.writestr(zipfile.ZipInfo("provenance.json"), json.dumps(provenance))
            for path, data in files.items():
                archive.writestr(zipfile.ZipInfo("payload/" + path), data, zipfile.ZIP_DEFLATED)
        self.pin = {
            "lockVersion": 1, "skillId": self.skill, "revision": revision,
            "capabilityId": "demo", "version": "1", "treeSha256": tree,
            "packageSha256": sha256(self.package.read_bytes()).hexdigest(),
            "profile": "synthetic", "dependencies": [],
        }
        self.lock.write_text(json.dumps(self.pin), encoding="utf-8")

    def read(self, **kwargs):
        return consumer.read_context(self.lock, self.package, GUIDE, receipts=self.receipts, **kwargs)

    def test_legacy_shape_and_budgets_with_no_session(self):
        pin = consumer.dependency_pin(self.pin)
        item = {"path": GUIDE, "sha256": sha256(BODY.encode()).hexdigest(),
                "bytes": len(BODY.encode()), "text": BODY}
        self.assertEqual(consumer.read_context(self.lock, self.package, GUIDE), {**pin, **item})
        self.assertEqual(consumer.read_contexts(self.lock, self.package, [GUIDE]),
                         {**pin, "items": [item], "skipped": [], "totalBytes": item["bytes"]})
        with patch.object(consumer, "_verified_member") as opened:
            with self.assertRaises(consumer.ContextBudgetExceeded):
                consumer.read_context(self.lock, self.package, GUIDE, max_bytes=0)
        opened.assert_not_called()
        with self.assertRaises(consumer.ContextBudgetExceeded):
            self.read(lines=(2, 2), max_bytes=len(REGION.encode()) - 1)
        self.assertEqual(self.receipts.snapshot(), [])

    def test_only_exact_confirmed_region_avoids_read(self):
        item = self.read(lines=(2, 2), max_bytes=len(REGION.encode()))
        receipt = item["receipt"]
        self.assertEqual(item["text"], REGION)
        self.assertEqual(receipt["sha256"], sha256(REGION.encode()).hexdigest())
        self.assertEqual(receipt["bytes"], len(REGION.encode()))
        self.assertEqual(receipt["lines"], [2, 2])
        self.assertEqual(receipt["pathSha256"], sha256(GUIDE.encode()).hexdigest())
        for private in (GUIDE, self.skill, str(self.root), REGION, str(self.run_id), "synthetic"):
            self.assertNotIn(private, json.dumps(receipt, ensure_ascii=False))
        self.assertEqual(self.receipts.snapshot(), [])
        self.assertEqual(self.read(lines=(2, 2))["text"], REGION)
        with self.assertRaises(ValueError):
            self.receipts.confirm(receipt, REGION[:-1])
        self.assertEqual(self.receipts.snapshot(), [])
        self.receipts.confirm(receipt, item["text"])
        with patch.object(consumer, "_read_archive_entry", wraps=consumer._read_archive_entry) as opened:
            hit = self.read(lines=(2, 2), max_bytes=0)
        self.assertEqual(hit, {"receiptRef": receipt["ref"]})
        self.assertEqual([call.args[1].filename for call in opened.call_args_list],
                         ["manifest.json", "provenance.json"])
        self.assertEqual(self.read()["text"], BODY)
        self.assertEqual(self.read(lines=(1, 2))["text"], "título\r\n" + REGION)
        for lines in ((0, 1), (2, 1), (1, 4)):
            with self.assertRaises(ValueError):
                self.read(lines=lines)

    def origin(self, *requests, member=GUIDE):
        return consumer.read_context_origin(self.lock, self.package, member, requests=requests or (None,))

    def assert_matrix(self, original, alternatives, origin):
        """Todos os subconjuntos de campos, inclusive a ref como alteração independente."""
        self.assertEqual(set(alternatives), original.keys() - {"ref"})
        ref = original["ref"]
        count = 0
        for flags in product((False, True), repeat=len(alternatives)):
            changes = {k: v for (k, v), flag in zip(alternatives.items(), flags) if flag}
            stale = {**original, **changes}
            for edited in (stale, recompute(stale), {**stale, "ref": "0" * 64}):
                for batch in ([edited], [original, edited], [edited, original]):
                    data = json.dumps([{"receipt": r} for r in batch]).encode()
                    for source in (origin, None):
                        valid = source is not None and edited == original
                        session = ContextReceipts(self.run_id)
                        if valid:
                            session.restore(batch, source)
                            self.assertEqual(session.snapshot(), [original])
                        else:
                            with self.assertRaises(ReceiptConflict):
                                session.restore(batch, source)
                            self.assertEqual(session.snapshot(), [])
                        for refs in ((), None, (ref,)):
                            count += 1
                            try:
                                result = build_envelope_from_bytes(
                                    data, exit_code=0, max_bytes=512, required_refs=refs,
                                    run_id=self.run_id, origin=source,
                                )
                            except ReceiptConflict:
                                self.assertFalse(valid)
                            else:
                                self.assertTrue(valid, (changes, edited["ref"], refs, source is None))
                                self.assertEqual(result.get("requiredRefs"), [ref] if refs else None)
                                self.assertEqual(result.get("coverage"), "unknown" if refs is None else None)
        self.assertEqual(count, 2 ** len(alternatives) * 3 * 3 * 2 * 3)

    def test_cartesian_all_fields_refs_orders_coverage_and_origin(self):
        self.pack("A\nB\nC", 1)
        identity = {
            "runSha256": "a" * 64, "pinSha256": "b" * 64, "revision": 2,
            "pathSha256": "c" * 64, "fileSha256": "d" * 64,
        }
        first = self.read(lines=(1, 2))["receipt"]
        self.assert_matrix(first, {
            **identity, "lines": [2, 3], "lineCount": 1, "fileLineCount": 4,
            "prefixBytes": 2, "prefixSha256": sha256(b"A\n").hexdigest(),
            "bytes": 3, "sha256": sha256(b"B\nC").hexdigest(),
        }, self.origin((1, 2)))
        whole = self.read()["receipt"]
        self.assertIsNone(whole["lines"])
        self.assert_matrix(whole, {
            **identity, "lines": [1, 3], "bytes": 4, "sha256": "d" * 64,
        }, self.origin())

    def test_independent_request_even_when_another_selection_is_entirely_valid(self):
        self.pack("A\nA\nA\n", 1)
        item = self.read(lines=(2, 2))
        receipt = item["receipt"]
        origin = self.origin((1, 1))
        member, = origin.members
        self.assertEqual(verify_receipt(receipt, self.run_id, self.pin, member, (2, 2)), receipt)
        for request in (None, (1, 1), (3, 3)):
            with self.assertRaises(ReceiptConflict):
                verify_receipt(receipt, self.run_id, self.pin, member, request)
        with self.assertRaises(ReceiptConflict):
            self.receipts.confirm(receipt, "A")
        self.assert_cli_batch([receipt], 7, requests=((1, 1),))
        self.assert_cli_batch([receipt], 0, requests=((2, 2),))

    def test_member_from_a_different_pin_cannot_supply_origin(self):
        receipt = self.read()["receipt"]
        old = self.origin()
        self.pack(BODY, 2)
        changed = recompute(receipt, revision=2, pinSha256=ContextReceipts.pin_digest(self.pin))
        with self.assertRaises(ReceiptConflict):
            verify_receipt(changed, self.run_id, self.pin, old.members[0], None)
        self.assertEqual(self.read()["receipt"], changed)

    def test_impossible_ranges_on_single_line_member(self):
        item = consumer.read_context(self.lock, self.package, "SKILL.md", lines=(1, 1),
                                     receipts=self.receipts)
        for lines in ([1, 2], [65537, 65537], [2, 2]):
            receipt = recompute(item["receipt"], lines=lines, lineCount=lines[1] - lines[0] + 1)
            with self.assertRaises(ReceiptConflict):
                self.receipts.confirm(receipt, "Base")
            self.assert_cli_batch([receipt], 7, requests=((1, 1),), member="SKILL.md")
            with self.assertRaises(ReceiptConflict):
                ContextReceipts(self.run_id, [receipt], origin=self.origin(tuple(lines), member="SKILL.md"))
        self.assertEqual(self.receipts.snapshot(), [])

    def assert_cli(self, command, status):
        with io.TextIOWrapper(io.BytesIO()) as output, redirect_stdout(output), \
                redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(main([*command, "--run-id", str(self.run_id)]), status, errors.getvalue())
            output.flush()
            if status in (6, 7):
                self.assertEqual(output.buffer.getvalue(), b"")
                self.assertIn("receipt_conflict" if status == 7 else "invalid_batch", errors.getvalue())
                self.assertNotIn(GUIDE, errors.getvalue())
                return None
            self.assertEqual(errors.getvalue(), "")
            return json.loads(output.buffer.getvalue())

    def assert_cli_batch(self, batch, status, *, requests, member=GUIDE, transform=None):
        path, kept = self.root / "batch.json", self.root / "kept.json"
        first, *extra = requests
        args = ["skill", "read-context", str(self.lock), str(self.package), "--member", member,
                "--delivered", str(path), "--max-bytes", "0"]
        if first:
            args.extend(["--lines", *map(str, first)])
        for pair in extra:
            args.extend(["--delivered-lines", *map(str, pair)] if pair else ["--delivered-whole"])
        data = json.dumps(batch).encode()
        path.write_bytes(transform(data) if transform else data)
        hit = self.assert_cli(args, status)
        if not status:
            expected = next(r["ref"] for r in batch if r["lines"] == (list(first) if first else None))
            self.assertEqual(hit, {"receiptRef": expected})

        data = json.dumps({"items": [{"receipt": r} for r in batch]}).encode()
        path.write_bytes(transform(data) if transform else data)
        args = ["envelope", "--file", str(path), "--json", "--keep", str(kept),
                "--origin", str(self.lock), str(self.package), member]
        for pair in requests:
            args.extend(["--lines", *map(str, pair)] if pair else ["--whole"])
        for coverage in ([], ["--refs-unknown"], ["--required-ref", batch[0]["ref"]]):
            kept.write_bytes(b"previous")
            result = self.assert_cli([*args, *coverage], status or (3 if coverage == ["--refs-unknown"] else 0))
            if status:
                self.assertEqual(kept.read_bytes(), b"previous")
            elif coverage == ["--refs-unknown"]:
                self.assertEqual(result["coverage"], "unknown")
            elif coverage:
                self.assertEqual(result["requiredRefs"], [batch[0]["ref"]])

    def test_five_reviews_all_coverages_and_orders(self):
        self.pack("A\nB\nC", 1)
        start = self.read(lines=(1, 2))["receipt"]
        head = self.read(lines=(1, 1))["receipt"]
        tail = self.read(lines=(3, 3))["receipt"]
        whole = self.read()["receipt"]
        self.assertEqual((start["bytes"], tail["prefixBytes"]), (4, 4))
        self.assertEqual(start["sha256"], tail["prefixSha256"])
        shifted = recompute(start, bytes=3, sha256=sha256(b"B\nC").hexdigest())
        same_size = recompute(start, sha256=sha256(b"B\nC\n").hexdigest())
        short = recompute(start, bytes=2)
        for other, request in ((head, (1, 1)), (tail, (3, 3)), (whole, None), (start, (1, 2))):
            requests = ((1, 2), request)
            for edited in (start, shifted, same_size, short, {**start, "lineCount": 1},
                           recompute(start, lineCount=1), {**shifted, "ref": start["ref"]}):
                for batch in ([other, edited], [edited, other]):
                    self.assert_cli_batch(batch, 0 if edited == start else 7, requests=requests)
        self.assert_cli_batch([shifted], 7, requests=((1, 2),))
        with self.assertRaises(ReceiptConflict):
            self.receipts.confirm(shifted, "B\nC")
        self.assertEqual(self.receipts.snapshot(), [])

    def test_same_strict_parser_in_both_commands(self):
        receipt = self.read(lines=(1, 2))["receipt"]
        for transform in (
            lambda b: b.replace(b'"lineCount": 2', b'"lineCount": 1, "lineCount": 2'),
            lambda b: b.replace(b'"lineCount": 2', b'"lineCount": 2, "lineCount": 1'),
            lambda b: b"\xef\xbb\xbf" + b, lambda b: b[:-1], lambda b: b + b"\xff",
            lambda b: b.replace(b'"lineCount": 2', b'"lineCount": NaN'),
        ):
            self.assert_cli_batch([receipt], 6, requests=((1, 2),), transform=transform)
        self.assert_cli_batch([receipt], 0, requests=((1, 2),))
        data = json.dumps([receipt]).encode()
        for cut in range(len(data)):
            with self.assertRaises(InvalidReceiptBatch):
                parse_batch(data[:cut], delivered=True)
        self.package.unlink()
        self.assert_cli_batch([receipt], 7, requests=((1, 2),))
        self.assert_cli_batch([receipt], 6, requests=((1, 2),), transform=lambda b: b[:-1])

    def test_same_size_shift_and_forged_prefix_are_rechecked_on_restore(self):
        self.pack("A\nB\nC\n", 1)
        item = self.read(lines=(2, 3))
        receipt = item["receipt"]
        self.assertEqual(receipt["prefixSha256"], sha256(b"A\n").hexdigest())
        for change in ({"sha256": sha256(b"A\nB\n").hexdigest()},
                       {"prefixSha256": sha256(b"B\n").hexdigest()}):
            forged = recompute(receipt, **change)
            with self.assertRaises(ReceiptConflict):
                self.receipts.confirm(forged, "A\nB\n" if "sha256" in change else item["text"])
            self.assert_cli_batch([forged], 7, requests=((2, 3),))

    def test_whole_text_in_batch_cannot_replace_independent_origin(self):
        self.pack("A\nB\nC", 1)
        whole = self.read()
        item = self.read(lines=(2, 2))
        ref = item["receipt"]["ref"]
        for order in ([whole, item], [item, whole]):
            for refs in (None, (), (ref,)):
                with self.assertRaises(ReceiptConflict):
                    build_envelope(json.dumps(order), exit_code=0, max_bytes=1,
                                   required_refs=refs, run_id=self.run_id)
                result = build_envelope(json.dumps(order), exit_code=0, max_bytes=512,
                                        required_refs=refs, run_id=self.run_id,
                                        origin=self.origin(None, (2, 2)))
                self.assertTrue(result["truncated"])

    def test_seeded_intervals_and_cuts(self):
        rng = random.Random(20261215)
        parts = ["\ufeffA\r\n", "β\n", "🙂\r", "Z\u2028", "\n", "fim"]
        self.pack("".join(parts), 1)
        for _ in range(100):
            first, last = sorted(rng.choices(range(0, len(parts) + 3), k=2))
            if first < 1 or last > len(parts):
                with self.assertRaises(ValueError):
                    self.read(lines=(first, last))
                continue
            session = ContextReceipts(self.run_id)
            item = consumer.read_context(self.lock, self.package, GUIDE, receipts=session,
                                         lines=(first, last))
            receipt = item["receipt"]
            expected = "".join(parts[first - 1:last])
            prefix = "".join(parts[:first - 1]).encode()
            self.assertEqual(item["text"], expected)
            self.assertEqual(receipt["prefixSha256"], sha256(prefix).hexdigest())
            self.assertEqual(receipt["prefixBytes"], len(prefix))
            with self.assertRaises(ValueError):
                session.confirm(receipt, expected[:rng.randrange(len(expected))])
            self.assertEqual(session.snapshot(), [])
            session.confirm(receipt, expected)
            data = json.dumps({"items": [item]}, ensure_ascii=False).encode()
            restored = ContextReceipts(self.run_id, [receipt], origin=self.origin((first, last)))
            self.assertEqual(restored.snapshot(), [receipt])
            for cut in rng.sample(range(len(data)), 8):
                with self.assertRaises(InvalidReceiptBatch):
                    build_envelope_from_bytes(data[:cut], exit_code=0, max_bytes=512,
                                              required_refs=(receipt["ref"],))

    def test_boundary_region_and_skipped_origin(self):
        self.pack("\n" * 65536, 1)
        lines = (65536, 65536)
        item = self.read(lines=lines, max_bytes=1)
        receipt = item["receipt"]
        self.assertEqual((receipt["prefixBytes"], receipt["fileLineCount"]), (65535, 65536))
        self.receipts = ContextReceipts(self.run_id)
        with self.assertRaises(consumer.ContextBudgetExceeded):
            self.read(lines=lines, max_bytes=0)
        with self.assertRaises(ValueError):
            self.receipts.confirm(receipt, "\n")
        with self.assertRaises(ValueError):
            self.read(lines=(65537, 65537))
        self.pack("\n" * 65537, 2)
        with patch.object(consumer, "_verified_member") as opened:
            with self.assertRaisesRegex(ValueError, "64 KiB"):
                self.read(lines=(1, 1))
            opened.assert_not_called()

    def test_cli_context_change_invalidates_same_run(self):
        ids = [str(uuid4()) for _ in range(3)]
        path = self.root / "confirmed.json"
        command = ["skill", "read-context", str(self.lock), str(self.package), "--member", GUIDE,
                   "--run-id", str(self.run_id), "--context-ids"]

        def read(scope, *args, status=0):
            with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(main([*command, *scope, *args]), status, errors.getvalue())
            if status:
                self.assertEqual(output.getvalue(), "")
            else:
                return json.loads(output.getvalue())

        receipt = read(ids)["receipt"]
        path.write_text(json.dumps([receipt]), encoding="utf-8")
        delivered = ("--delivered", str(path))
        self.assertEqual(read(ids, *delivered), {"receiptRef": receipt["ref"]})
        batch = self.root / "batch.json"
        batch.write_text(json.dumps({"receipt": receipt}), encoding="utf-8")

        def envelope(scope):
            with io.TextIOWrapper(io.BytesIO()) as output, redirect_stdout(output), redirect_stderr(io.StringIO()):
                return main(["envelope", "--file", str(batch), "--required-ref", receipt["ref"],
                             "--origin", str(self.lock), str(self.package), GUIDE,
                             "--run-id", str(self.run_id), "--context-ids", *scope])

        self.assertEqual(envelope(ids), 0)
        for index in range(3):
            changed = ids.copy()
            changed[index] = str(uuid4())
            read(changed, *delivered, status=7)
            self.assertEqual(envelope(changed), 7)
            self.assertNotEqual(read(changed)["receipt"]["ref"], receipt["ref"])
            self.assertNotIn(ids[index], json.dumps(receipt))

    def test_new_digest_and_new_revision_each_force_delivery(self):
        first = self.read(lines=(2, 2))
        self.receipts.confirm(first["receipt"], first["text"])
        changed = BODY.replace("fim", "sim")
        self.pack(changed, 1)
        second = self.read(lines=(2, 2))
        self.assertNotEqual(first["sha256"], second["sha256"])
        self.receipts.confirm(second["receipt"], second["text"])
        self.pack(changed, 2)
        third = self.read(lines=(2, 2))
        self.assertEqual(second["text"], third["text"])
        self.assertNotEqual(second["receipt"]["ref"], third["receipt"]["ref"])

    def test_batch_counts_delivered_bytes_and_skips_only_confirmed_members(self):
        def batch(limit):
            return consumer.read_contexts(self.lock, self.package, ["SKILL.md", GUIDE],
                                          max_total_bytes=limit, receipts=self.receipts)

        first = batch(4)
        self.assertEqual((first["totalBytes"], first["avoidedRereads"]), (4, 0))
        self.assertEqual(first["skipped"], [{"path": GUIDE, "reason": "total_budget",
                                             "bytes": len(BODY.encode())}])
        base, = first["items"]
        self.receipts.confirm(base["receipt"], base["text"])
        second = batch(len(BODY.encode()))
        self.assertEqual((second["totalBytes"], second["avoidedRereads"]), (len(BODY.encode()), 1))
        ref, guide = second["items"]
        self.assertEqual(ref, {"receiptRef": base["receipt"]["ref"]})
        self.receipts.confirm(guide["receipt"], guide["text"])
        with patch.object(consumer, "_verified_member") as opened:
            last = batch(0)
        opened.assert_not_called()
        self.assertEqual((last["totalBytes"], last["avoidedRereads"]), (0, 2))
        self.assertEqual(self.read(lines=(2, 2))["text"], REGION)

    def test_hit_still_checks_revocation_and_zip(self):
        item = self.read()
        self.receipts.confirm(item["receipt"], item["text"])
        revoked = self.root / "revoked.json"
        revoked.write_text(json.dumps({"revocationVersion": 1,
                                       "revisions": [consumer.dependency_pin(self.pin)]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "revogada"):
            self.read(revocations=revoked)
        with self.package.open("ab") as stream:
            stream.write(b"x")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.read()

    def test_compaction_keeps_required_refs_and_cannot_confirm_cut_body(self):
        self.pack(BODY * 200, 2)
        result = consumer.read_contexts(self.lock, self.package, [GUIDE, "SKILL.md"],
                                        receipts=self.receipts)
        item, base = result["items"]
        refs = (item["receipt"]["ref"], base["receipt"]["ref"])
        batch = json.dumps(result)
        origin = ContextOrigin(self.pin, self.origin().members + self.origin(member="SKILL.md").members)
        envelope = build_envelope(batch, exit_code=0, max_bytes=512, required_refs=refs,
                                  run_id=self.run_id, origin=origin)
        self.assertTrue(envelope["truncated"])
        self.assertEqual(envelope["requiredRefs"], list(refs))
        for render in (render_json, render_text):
            self.assertLessEqual(len(render(envelope).encode()), 512)
            for required in refs:
                self.assertIn(required, render(envelope))
        with self.assertRaises(ValueError):
            self.receipts.confirm(item["receipt"], envelope["body"])
        self.assertEqual(self.read()["text"], item["text"])
        with self.assertRaises(EnvelopeBudgetExceeded):
            build_envelope(batch, exit_code=0, max_bytes=300, required_refs=refs,
                           run_id=self.run_id, origin=origin)

    def test_cli_compaction_preserves_confirmed_reference(self):
        item = self.read(lines=(2, 2))
        self.receipts.confirm(item["receipt"], item["text"])
        ref = self.read(lines=(2, 2))["receiptRef"]
        log = self.root / "batch.json"
        log.write_text(json.dumps({"items": [item], "message": "warning"}, indent=2),
                       encoding="utf-8")
        with io.TextIOWrapper(io.BytesIO()) as output, redirect_stdout(output):
            self.assertEqual(main(["envelope", "--file", str(log), "--json", "--max-bytes", "512",
                                   "--required-ref", ref, "--run-id", str(self.run_id),
                                   "--origin", str(self.lock), str(self.package), GUIDE, "--lines", "2", "2"]), 0)
            envelope = json.loads(output.buffer.getvalue())
        self.assertTrue(envelope["truncated"])
        self.assertIn("warning", envelope["body"])
        self.assertEqual(envelope["requiredRefs"], [ref])

    def test_cli_empty_unknown_missing_and_retry(self):
        log = self.root / "batch.json"
        kept = self.root / "kept.json"
        ref = self.read()["receipt"]["ref"]
        log.write_text('{"items":[]}', encoding="utf-8")

        def run(status, *args):
            with io.TextIOWrapper(io.BytesIO()) as output, redirect_stdout(output), \
                    redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(main(["envelope", "--file", str(log), "--json", *args]), status)
                if status in (4, 5, 6, 7):
                    self.assertEqual(output.buffer.getvalue(), b"")
                    return json.loads(errors.getvalue())
                self.assertEqual(errors.getvalue(), "")
                return json.loads(output.buffer.getvalue())

        self.assertEqual(run(0)["critical"], 0)
        self.assertEqual(run(3, "--refs-unknown")["coverage"], "unknown")
        args = ("--required-ref", ref, "--keep", str(kept))
        error = run(4, *args)
        self.assertEqual(error["code"], "missing_required_refs")
        self.assertEqual(error["missingRefs"], [ref])
        text_only = json.dumps({"items": [{"text": ref}]})
        for encoding in ("utf-8", "utf-8-sig"):
            log.write_bytes(text_only.encode(encoding))
            if encoding == "utf-8":
                self.assertEqual(run(4, *args)["missingRefs"], [ref])
            else:
                self.assertEqual(run(6, *args)["code"], "invalid_batch")
            log.write_bytes(text_only[:-1].encode(encoding))
            error = run(6, *args)
            self.assertEqual(error["code"], "invalid_batch")
            self.assertIn("Reenvie", error["message"])
            self.assertFalse(kept.exists())
        log.write_bytes(json.dumps({"items": [self.read()]}).encode())
        self.assertEqual(run(7, *args)["code"], "receipt_conflict")
        args += ("--origin", str(self.lock), str(self.package), GUIDE)
        self.assertEqual(run(7, *args, "--run-id", str(uuid4()))["code"], "receipt_conflict")
        args += ("--run-id", str(self.run_id))
        self.assertEqual(run(5, *args, "--max-bytes", "63")["code"], "insufficient_budget")
        self.assertFalse(kept.exists())
        self.assertEqual(run(0, *args)["requiredRefs"], [ref])
        self.assertEqual(kept.read_bytes(), log.read_bytes())

    def test_cli_restore_across_calls_and_reject_invalid_or_foreign_receipts(self):
        path = self.root / "receipts.json"
        command = ["skill", "read-context", str(self.lock), str(self.package), "--member", GUIDE,
                   "--lines", "2", "2", "--run-id", str(self.run_id)]

        def run(*args, status=0):
            with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(main([*command, *args]), status, errors.getvalue())
            if status:
                self.assertEqual(output.getvalue(), "")
                return
            return json.loads(output.getvalue())

        run("--run-id", "invalid", status=1)
        item = run()
        with self.assertRaises(ValueError):
            self.receipts.confirm(item["receipt"], item["text"])
        self.assertEqual(self.read(lines=(2, 2)), item)
        self.receipts.confirm(item["receipt"], item["text"])
        path.write_text(json.dumps(self.receipts.snapshot()), encoding="utf-8")
        hit = run("--delivered", str(path))
        self.assertEqual(hit, {"receiptRef": item["receipt"]["ref"]})
        run("--delivered", str(path), "--run-id", str(uuid4()), status=7)
        path.write_text(json.dumps([{**item["receipt"], "bytes": 0}]), encoding="utf-8")
        run("--delivered", str(path), status=7)
        self.assertEqual(run("--run-id", str(uuid4()))["text"], REGION)
