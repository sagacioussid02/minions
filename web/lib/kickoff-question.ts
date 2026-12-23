/**
 * The crew's "no active charter" question offers a CLI command
 * (`minions kickoff <project>`). Most console users have no CLI, so the
 * console can run it for them. This recognises that question; the server
 * route re-checks it, the client only uses it to show the button.
 */

/** Repo whose `kickoff.yml` workflow holds the kickoff meeting. */
export const KICKOFF_REPO = "sagacioussid02/minions-org";
export const KICKOFF_WORKFLOW = "kickoff.yml";

// Same shape the workflow accepts: it is spliced into a shell command there.
const PROJECT_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/;
const CHARTER_QUESTION = /no active charter/i;
const KICKOFF_COMMAND = /`minions kickoff ([^\s`]+)`/;

/** The project to kick off, or null when this is not a missing-charter question. */
export function kickoffProjectOf(q: { question: string; project: string }): string | null {
  if (!CHARTER_QUESTION.test(q.question)) return null;
  const fromCommand = KICKOFF_COMMAND.exec(q.question)?.[1];
  const project = fromCommand ?? q.project;
  return PROJECT_NAME.test(project) ? project : null;
}
