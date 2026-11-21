"""Explicit Office → PDF → LiteParse processing with a retained rendition."""

import subprocess
import tempfile
from pathlib import Path

from chunk_embed.identity import digest, identifier

from ..contracts import SourceDescriptor
from ..errors import EngineUnavailableError, EvidenceIntegrityError, ResourceLimitError
from ..sources import OFFICE
from .liteparse import LiteParseParser


class LiteParseOfficeParser(LiteParseParser):
    def __init__(self, *, executable, artifact_directory, qualification=None):
        super().__init__(qualification=qualification)
        self.executable = str(Path(executable).resolve())
        self.artifact_directory = str(Path(artifact_directory).resolve())
        self.capabilities = self.capabilities.model_copy(
            update={"engine_id": "liteparse_office_rendered", "formats": list(OFFICE.values())}
        )

    def parse(self, payload, source, options):
        if options.required_precision in {"slide", "cell"}:
            raise EvidenceIntegrityError(
                "Rendered pages cannot establish original Office slide/cell positions"
            )
        if (
            options.include_notes
            or options.include_comments
            or options.include_deleted_revisions
            or options.include_hidden
        ):
            raise EvidenceIntegrityError(
                "Office rendition cannot establish requested inclusion policy"
            )
        if not Path(self.executable).is_file():
            raise EngineUnavailableError("An explicit local LibreOffice executable is required")
        converter_version = (
            subprocess.run(
                [self.executable, "--version"],
                check=True,
                capture_output=True,
                timeout=min(15, options.deadline_seconds),
            )
            .stdout.decode("utf-8", errors="replace")
            .strip()
        )
        receipt = getattr(self, "qualification_receipt", None)
        if receipt is not None and receipt.get("converter_version") != converter_version:
            raise EvidenceIntegrityError("LibreOffice version differs from the qualified profile")
        with tempfile.TemporaryDirectory(prefix="document-parser-rendition-") as temporary:
            root = Path(temporary)
            suffix = next(key for key, media in OFFICE.items() if media == source.media_type)
            original = root / ("source." + suffix)
            original.write_bytes(payload)
            profile = root / "profile"
            user = profile / "user"
            user.mkdir(parents=True)
            (user / "registrymodifications.xcu").write_text(
                """<?xml version="1.0"?><oor:items xmlns:oor="http://openoffice.org/2001/registry"><item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item></oor:items>"""
            )
            subprocess.run(
                [
                    self.executable,
                    "-env:UserInstallation=" + profile.as_uri(),
                    "--headless",
                    "--safe-mode",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(root),
                    str(original),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=options.deadline_seconds,
            )
            rendered = root / "source.pdf"
            if not rendered.is_file():
                raise EngineUnavailableError("LibreOffice did not produce a PDF rendition")
            if rendered.stat().st_size > options.max_source_bytes:
                raise ResourceLimitError("Rendered PDF exceeds byte budget")
            pdf = rendered.read_bytes()
        sha = digest(pdf)
        output = Path(self.artifact_directory)
        output.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = output / (sha + ".pdf")
        if target.is_symlink():
            raise EvidenceIntegrityError("Rendition output cannot be a symbolic link")
        try:
            with target.open("xb") as stream:
                stream.write(pdf)
        except FileExistsError:
            if digest(target.read_bytes()) != sha:
                raise EvidenceIntegrityError("Existing rendition digest mismatch") from None
        derived = SourceDescriptor(
            document_id=source.document_id,
            source_version_id=sha,
            sha256=sha,
            media_type="application/pdf",
            byte_size=len(pdf),
            tenant_id=source.tenant_id,
            workspace_id=source.workspace_id,
            policy_refs=source.policy_refs,
        )
        document = super().parse(pdf, derived, options)
        conversion = {
            "rendition_sha256": sha,
            "source_sha256": source.sha256,
            "converter": "libreoffice",
            "converter_version": converter_version,
            "config_digest": digest({"headless": True, "safe_mode": True, "macro_security": 3}),
            "artifact_ref": identifier("local-rendition", sha),
            "local_path": str(target),
            "size_bytes": len(pdf),
        }
        return document.model_copy(
            update={
                "source": source,
                "generation_id": identifier(
                    "office-rendition-parse", source.sha256, sha, converter_version, options
                ),
                "evidence": [
                    e.model_copy(
                        update={
                            "source_version_id": source.source_version_id,
                            "locator": {
                                **e.locator,
                                "coordinate_space": "rendered_pdf",
                                "rendition_sha256": sha,
                                "original_source_precision": "document",
                            },
                        }
                    )
                    for e in document.evidence
                ],
                "extensions": {
                    **document.extensions,
                    "conversion": conversion,
                    "original_source_precision": "document",
                },
            }
        )
