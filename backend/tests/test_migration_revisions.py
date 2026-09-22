"""PostgreSQL enforces Alembic's default VARCHAR(32) revision column."""
import ast
from pathlib import Path


def test_migration_revision_ids_fit_alembic_version_column():
    versions = Path(__file__).parents[1] / 'migrations' / 'versions'
    for path in versions.glob('*.py'):
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == 'revision'
                for target in node.targets
            ):
                revision = ast.literal_eval(node.value)
                assert 0 < len(revision) <= 32, (path.name, revision)
