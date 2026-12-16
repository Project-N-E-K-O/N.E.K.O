from utils.storage.migration import _iter_existing_runtime_entries, migrated_runtime_entry_names


def test_runtime_entries_select_only_the_existing_hobby_directory(tmp_path):
    assert _iter_existing_runtime_entries(tmp_path) == []

    companion = tmp_path / "companion"
    (companion / "unrelated").mkdir(parents=True)
    assert _iter_existing_runtime_entries(tmp_path) == []

    (companion / "hobbies").mkdir()
    assert _iter_existing_runtime_entries(tmp_path) == ["companion/hobbies"]
    assert migrated_runtime_entry_names(tmp_path).count("companion/hobbies") == 1
