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
      <div className="grid gap-2 text-muted-foreground" data-testid="coderabbit-required-settings">
        <p className="m-0 text-foreground font-medium">Required review settings</p>
        <p className="m-0">
          In CodeRabbit, an organization admin sets these under Global overrides. If the organization uses workspace
          settings, set them on the workspace instead. Enforce them there so a pull request cannot change them.
        </p>
        <ul className="m-0 grid gap-1 list-disc pl-5">
          <li>Review progress: on</li>
          <li>Automatic approvals: on</li>
          <li>Approve skipped reviews: off</li>
          <li>Allow author approval commands: off</li>
        </ul>
        <p className="m-0">
          Tares needs a finished check and a formal approval. GitHub reports an approval requested by the pull
          request author like any other approval, so Tares cannot tell them apart.
        </p>
        <p className="m-0">
          <a href="https://docs.coderabbit.ai/configuration/guides/enforce" target="_blank" rel="noopener noreferrer"
             className="text-foreground underline" data-testid="coderabbit-settings-help">CodeRabbit configuration guide {"↗"}</a>
        </p>
      </div>
      <p className="m-0 text-muted-foreground">
        {project
          ? "After installation and configuration, open a pull request on GitHub and wait for its review, then return here and check repositories."
          : "Save this connection, pick CodeRabbit under Review in the project's Settings, and check its repositories after a pull request has been reviewed."}
      </p>
    </div>
  );
}
