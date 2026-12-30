.. _automation_traverse-shared-session:

====================
Shared session tasks
====================

Several jobs often need the same expensive setup: open a browser, pick a
store, or connect a client. Write a parent task that owns that setup, and
write children that do the per-job work. Children that pass the same parent
arguments share one parent node, so the setup runs once and the children
run one after another on that session.

The :ref:`manager page <automation_traverse-manager>` covers
:meth:`~automation_traverse.manager.TaskManager.queue_task`,
:meth:`~automation_traverse.manager.TaskManager.run_until_idle`, and a
non-blocking source. This page is the task shape that reuses parent setup
across those submissions.

Graph shape
===========

Subclassing declares the parent. :class:`~automation_traverse.task.TaskMeta`
fills :attr:`~automation_traverse.task.Task.PARENTS` from the class bases.
Leave that list as the metaclass wrote it.

::

    Task
     └── StoreSession(postal_code, store_name)
          ├── SearchItem(query="milk", ...)
          └── SearchItem(query="eggs", ...)
     └── StoreSession(other store)
          └── SearchItem(...)

:meth:`~automation_traverse.runner.RunnerGraph.add_task` builds each parent
as ``Parent(parent_args)``. ``parent_args`` are the child's argument values
whose keys appear in the parent's
:attr:`~automation_traverse.task.Task.ARGUMENTS`. The parent key is the
parent class plus those values. Argument names are sorted, so key order
does not create a second parent.

Direct subclasses of :class:`~automation_traverse.task.Task` hang under the
base ``Task`` root. Two session parents in one run are siblings and execute
serially. When the runner switches to the other session,
:meth:`~automation_traverse.runner.RunnerGraph.teardown_outstanding` tears
the first session down.

Session parent
==============

The parent owns the shared resource.

* Leave :attr:`~automation_traverse.task.Task.DISCOVER` false when a suite
  walk should skip the parent as a leaf. Set
  :attr:`~automation_traverse.task.Task.ON_DEMAND` when a caller may select
  it by name.
* Put the keys that identify the session in ``ARGUMENTS``. Each value is a
  scalar: ``None``, ``str``, ``int``, ``float``, or ``bool``.
* Accept the traverse argument mapping in ``__init__``. The graph constructs
  the parent from those values, and
  :meth:`~automation_traverse.task.Task.clone` returns
  ``self.__class__(self.args)``. A subclass that overrides ``__init__``
  calls ``super().__init__``.
* Do the expensive work in :meth:`~automation_traverse.task.Task.setup`.
  List every object a child needs in
  :attr:`~automation_traverse.task.Task.PRESENTED_ATTRS`. Those attributes
  are copied onto each child after the parent finishes.
* :meth:`~automation_traverse.task.Task.run` can be a no-op when setup
  already presented the session. Presented attributes are captured after
  the parent run, so a value set in ``setup`` or in ``run`` is visible to
  children.
* Register cleanup with :meth:`~automation_traverse.task.Task.add_teardown`
  as soon as the resource exists.
  :meth:`~automation_traverse.task.Task.execute_teardown` calls
  :meth:`~automation_traverse.task.Task.teardown` when
  :attr:`~automation_traverse.task.Task.teardown_stack` has entries. A
  callback registered before a later setup failure still runs, so a
  browser that opened and then failed to pick a store still quits.

Work child
==========

The child subclasses the session parent and does one job on the presented
session.

* Include the parent keys on the child instance. The graph copies those
  values when it builds the parent. ``TaskMeta`` already merges the
  parent's ``ARGUMENTS`` into the child's.
* :attr:`~automation_traverse.task.Task.SETUP_DEFINED` is true when that
  class body defines ``setup``. A child that leaves ``setup`` undefined
  skips setup on the child instance, and the parent's setup still runs on
  the parent node. A child that defines ``setup`` runs that method after
  presented attributes are copied. Open the shared resource on the parent.
* Children of one parent run serially. One shared driver serves one child
  at a time.
* Catch a per-child error when sibling jobs should continue. A raised
  exception fails that child. A parent setup or run failure copies the
  parent status, error, and error text onto each child and skips the
  child run.
* Leave the shared resource on the parent. The parent stays up until its
  children finish, until the runner switches sessions, or until the graph
  run ends.
* :meth:`~automation_traverse.manager.TaskManager.queue_task` admits each
  submission with ``allow_duplicate=True``. Two children with identical
  arguments both run. The parent node stays shared.

Injecting factories and loaded rows
===================================

Parent construction receives argument values only.
:meth:`~automation_traverse.manager.TaskManager.queue_task` cannot pass a
factory, a database row, or another live object into that constructor.
``ARGUMENTS`` hold scalars, so those objects stay off the argument dict.

Install a run-scoped context before the graph starts, read it in parent
``setup``, and clear it after the run. A
:class:`~contextvars.ContextVar` follows the worker thread that runs the
graph:

.. code-block:: python

   from contextvars import ContextVar

   session_factory: ContextVar[object] = ContextVar("session_factory")

   class StoreSession(Task):
       ON_DEMAND = True
       ARGUMENTS = {"postal_code": "", "store_name": ""}
       PRESENTED_ATTRS = ["browser"]

       def setup(self) -> None:
           factory = session_factory.get()
           self.browser = factory(self.context)
           self.add_teardown(self.browser.quit)

Tests install the same context. Production code sets the factory the
process actually uses.

Admitting more work during a batch
==================================

A finite batch uses :meth:`~automation_traverse.manager.TaskManager.run_until_idle`.
While the graph still has work,
:meth:`~automation_traverse.manager.TaskManager.between_tasks` polls
``source``. The source returns the ``(task, meta)`` pairs that are ready
now. It returns promptly when nothing is ready.
:meth:`~automation_traverse.manager.TaskManager.run_until_idle` returns
when the graph is idle, and that idle return skips a further source poll.

A worker that waits on an external queue can keep the blocking wait
outside the manager:

1. Block until the first job arrives.
2. Queue the matching child and call ``run_until_idle`` with a
   non-blocking source that drains whatever else is ready.
3. A job that arrives while a session is still up joins that run,
   including a job that needs a different session parent.
4. A job that arrives after the run returns waits for the next outer
   wait.

:meth:`~automation_traverse.manager.TaskManager.run_until_idle` and
:meth:`~automation_traverse.manager.TaskManager.start_runner` run the
graph on a worker thread. Use thread-local state and database connections
on that thread. ``on_done`` also runs on the thread that prunes, which is
that worker during those two calls.

Worked example
==============

``StoreSession`` opens one browser for a postal code and store name.
``SearchItem`` searches on the presented browser. Two searches for the
same store share one ``setup`` and one ``quit``. A second store opens a
second browser after the first session tears down.

.. code-block:: python

   import asyncio

   from automation_traverse.emitters.terminal import TerminalEmitter
   from automation_traverse.manager import TaskManager
   from automation_traverse.runner import RunOptions
   from automation_traverse.task import RUN_SUCCESS, Task

   opened = []


   class Browser:
       def __init__(self, context):
           self.context = context
           self.queries = []
           self.quits = 0

       def search(self, query):
           self.queries.append(query)
           return [query]

       def quit(self):
           self.quits += 1


   class StoreSession(Task):
       """Open one browser and present it to search children."""

       ON_DEMAND = True
       ARGUMENTS = {"postal_code": "", "store_name": ""}
       PRESENTED_ATTRS = ["browser"]

       def setup(self) -> None:
           self.browser = Browser(self.context)
           opened.append(self.browser)
           self.add_teardown(self.browser.quit)

       def run(self) -> None:
           pass


   class SearchItem(StoreSession):
       """Search once on the parent session."""

       ON_DEMAND = True
       ARGUMENTS = {"query": ""}

       def run(self) -> None:
           try:
               hits = self.browser.search(self.args["query"])
           except Exception as err:
               self.log_response({"query": self.args["query"], "error": str(err)})
               return
           self.log_response({"query": self.args["query"], "hits": hits})


   async def main() -> None:
       manager = TaskManager()
       milk = manager.queue_task(
           SearchItem(
               {
                   "query": "milk",
                   "store_name": "Main",
                   "postal_code": "00000",
               }
           )
       )
       eggs = manager.queue_task(
           SearchItem(
               {
                   "postal_code": "00000",
                   "store_name": "Main",
                   "query": "eggs",
               }
           )
       )
       other = manager.queue_task(
           SearchItem(
               {
                   "query": "milk",
                   "store_name": "Main",
                   "postal_code": "11111",
               }
           )
       )
       opts = RunOptions(emitters=[TerminalEmitter(use_color=False)])
       await manager.run_until_idle(opts)

       for tracker in (milk, eggs, other):
           if tracker.task.status != RUN_SUCCESS:
               raise RuntimeError(tracker.task.error_text)

       assert len(opened) == 2
       assert opened[0].queries == ["milk", "eggs"]
       assert opened[0].quits == 1
       assert opened[1].queries == ["milk"]
       assert opened[1].quits == 1
       assert milk.task.browser is opened[0]
       assert eggs.task.browser is opened[0]
       assert other.task.browser is opened[1]


   if __name__ == "__main__":
       asyncio.run(main())

Checklist
=========

* Subclass the session parent so ``PARENTS`` lists that class.
* Pass the parent argument values on every child instance.
* Construct tasks from the traverse argument mapping.
* Present the live session from the parent and register its cleanup with
  ``add_teardown``.
* Keep factories and loaded rows on a run-scoped context.
* Catch a child failure when later siblings should still run.
* Drain a non-blocking source while ``run_until_idle`` still has work, and
  wait for later jobs outside that call.
