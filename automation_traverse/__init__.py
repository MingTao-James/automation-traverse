"""
automation-traverse runs :class:`~automation_traverse.task.Task` subclasses
as a directed graph.

Subclass ``Task``. A child that subclasses a parent shares that parent's
setup when the child passes the same parent argument values. The graph
builds each parent from those values. Register cleanup with
:meth:`~automation_traverse.task.Task.add_teardown`. Queue work with
:meth:`~automation_traverse.manager.TaskManager.queue_task` and wait with
:meth:`~automation_traverse.manager.TaskManager.run_until_idle`.

Shared session tasks:
https://docs.sudovim.net/automation-traverse/latest/automation_traverse/shared_session.html
"""

from automation_traverse.manager import TaskSource

__all__ = ["TaskSource"]
