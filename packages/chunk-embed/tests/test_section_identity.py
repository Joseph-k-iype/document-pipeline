def test_content_fingerprint_survives_source_relocation_and_block_renaming():
    from chunk_embed.provenance import section_fingerprint

    a = section_fingerprint(
        "version-a", [{"block_id": "old", "start": 0, "end": 5, "text": "Hello"}]
    )
    b = section_fingerprint(
        "version-b", [{"block_id": "new", "start": 10, "end": 15, "text": "Hello"}]
    )
    assert a.content_sha256 == b.content_sha256
    assert a.source_bound_sha256 != b.source_bound_sha256
