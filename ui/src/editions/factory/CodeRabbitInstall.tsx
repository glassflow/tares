import { Button } from "../../components/edition";

const INSTALL_URL = "https://github.com/apps/coderabbitai/installations/new";

/** GitHub grants access; the repository check in Tares reads evidence of reviews. */
export function CodeRabbitInstall({ project = false }: { project?: boolean }) {
  return (
    <div className="grid min-w-0 gap-2 text-[13px]" data-testid="coderabbit-install-guide">
      <p className="m-0 text-muted-foreground">
        Install CodeRabbit on GitHub and give it access only to the repositories you want it to review.
        An organization owner may need to approve access. Manage your trial or subscription in CodeRabbit.
      </p>
      <div>
        <Button asChild variant="secondary">
          <a href={INSTALL_URL} target="_blank" rel="noopener noreferrer" data-testid="coderabbit-install">
            Install CodeRabbit on GitHub {"↗"}
          </a>
        </Button>
      </div>
      <p className="m-0 text-muted-foreground">
        {project
          ? "After installation, open a pull request on GitHub and wait for its review, then return here and check repositories."
          : "Save this connection, pick CodeRabbit under Review in the project's Settings, and check its repositories after a pull request has been reviewed."}
      </p>
    </div>
  );
}
