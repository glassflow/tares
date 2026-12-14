// The cell's GitHub web address, as /health gives it; github.com until it answers or when it says nothing.
let web = "https://github.com";

export const setGithubWeb = (url?: string) => { if (url) web = url.replace(/\/+$/, ""); };

/** A page on the cell's GitHub, from its path (`owner/name/pull/7`). */
export const githubUrl = (path: string) => `${web}/${path}`;
