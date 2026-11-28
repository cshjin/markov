// MarkovStudio pixel wordmark, traced from a 6px grid: "markov" and the accent dot.
// Letters are rectilinear outlines, so the same paths fill, mask and draw as strokes.
export const MARKOV_WORDMARK = {
  width: 192,
  height: 36,
  letters: [
    { letter: "m", d: "M0 6H24V12H18V36H12V12H6V36H0V6ZM24 12H30V36H24V12Z" },
    { letter: "a", d: "M36 6H60V36H36V18H54V12H36V6ZM42 24V30H54V24H42Z", counter: "M42 24H54V30H42Z" },
    { letter: "r", d: "M66 6H84V12H72V36H66V6ZM84 12H90V18H84V12Z" },
    { letter: "k", d: "M96 0H102V18H114V24H102V36H96V0ZM114 6H120V18H114V6ZM114 24H120V36H114V24Z" },
    { letter: "o", d: "M126 6H150V36H126V6ZM132 12V30H144V12H132Z", counter: "M132 12H144V30H132Z" },
    { letter: "v", d: "M156 6H162V24H156V6ZM162 24H174V36H162V24ZM174 6H180V24H174V6Z" },
  ],
  dot: "M186 30H192V36H186Z",
} as const

/** The Markov mark in a 64px box: rounded square, M stroke and accent dot. */
export const MARKOV_MARK = {
  background: "#173e35",
  stroke: "#d5f3d3",
  accent: "#c2eb8e",
  path: "M15 44V21l17 15 17-15v23",
} as const
