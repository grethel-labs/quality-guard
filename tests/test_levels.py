from fakes import FakeAdapter, FakeExecutor
from git_repo import GitRepo
from quality_guard.adapters.base import RunUnit
from quality_guard.rules.house import load_house
from quality_guard.scan import Mode, scan


async def test_a_tool_can_be_made_advisory_and_layout_is_checked(git_repo: GitRepo) -> None:
    house = git_repo.path.parent / "house"
    house.mkdir()
    (house / "house.yaml").write_text("a:\n  level: warning\nlayout:\n  required: [LICENSE]\n")
    git_repo.write("x.py", "x\n")
    git_repo.commit()

    class Configured(FakeAdapter):
        def applies(self, unit: RunUnit) -> bool:
            return True

    result = await scan(
        git_repo.path,
        load_house(house),
        Mode.FULL,
        FakeExecutor(),
        adapters=[Configured()],
        trials={},
    )
    assert [(f.tool, f.level) for f in result.findings] == [
        ("layout", "error"),
        ("a", "warning"),
    ]
