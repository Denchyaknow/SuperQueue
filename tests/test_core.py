import importlib


App = importlib.import_module("SuperQueue.App")


def test_parse_relative_schedule_has_cron_expression():
    cron, description = App.parse_schedule("4h")
    assert len(cron.split()) == 5
    assert description.startswith("one-shot at")


def test_project_status_is_normalized():
    issue = {
        "projectItems": [
            {"status": {"name": "In Progress"}},
            {"status": {"name": "Blocked"}},
        ]
    }
    assert App.issue_project_status(issue) == "INPROGRESS/BLOCKED"


def test_prepare_issue_removes_heavy_github_payloads():
    issue = {
        "number": 7,
        "title": "Bug",
        "comments": [{"body": "large payload"}],
        "projectItems": [{"status": {"name": "Todo"}}],
    }
    clean = App.prepare_issue(issue, {"slug": "Owner/Repo"}, "/tmp/repo")
    assert clean["key"] == "Owner/Repo#7"
    assert clean["comment_count"] == 1
    assert clean["project_status"] == "TODO"
    assert "comments" not in clean
    assert "projectItems" not in clean

