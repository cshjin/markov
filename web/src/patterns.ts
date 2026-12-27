// HTML5 <input pattern="..."> values compiled by modern browsers with the RegExp /v flag.
// Using String.raw keeps backslash escapes identical to DOM attribute strings.

export const HANDLE_PATTERN = String.raw`[a-z][a-z0-9_\-]{1,31}`
export const SKILL_HANDLE_PATTERN = String.raw`[a-z][a-z0-9\-]{1,39}`
export const CAPABILITY_KEY_PATTERN = String.raw`[a-z][a-z0-9_\-]{1,79}`
export const RESEARCH_KEY_PATTERN = String.raw`[a-zA-Z0-9][a-zA-Z0-9_.\-]{0,99}`
export const MODEL_PROFILE_KEY_PATTERN = String.raw`[a-z][a-z0-9_\-]{1,63}`
export const SLACK_TEAM_ID_PATTERN = String.raw`[TE][A-Z0-9_\-]{2,63}`
export const SLACK_CHANNEL_ID_PATTERN = String.raw`[CG][A-Z0-9_\-]{2,63}`
export const GIT_COMMIT_PATTERN = String.raw`[0-9a-fA-F]{7,64}`
export const GIT_BRANCH_PATTERN = String.raw`[A-Za-z0-9_][A-Za-z0-9._\/+\-]{0,199}`
export const GIT_SUBDIR_PATTERN = String.raw`[A-Za-z0-9._\-][A-Za-z0-9._\/\-]{0,299}`
