import { createUniqueId, For, Show, type ComponentProps } from "solid-js"
import { MARKOV_WORDMARK } from "../../components/markov-brand"

/** The MarkovStudio wordmark. `outline` strokes normalized paths for the first-launch drawing. */
export function Wordmark(
  props: Pick<ComponentProps<"svg">, "class"> & { fade?: boolean; muted?: boolean; outline?: boolean },
) {
  const mask = createUniqueId()
  const maskGradient = createUniqueId()
  const { width, height } = MARKOV_WORDMARK

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox={`0 0 ${width} ${height}`}
      fill="none"
      role="img"
      aria-label="MarkovStudio"
      classList={{
        [props.class ?? ""]: !!props.class,
        "overflow-visible [&_path]:[vector-effect:non-scaling-stroke]": props.outline,
      }}
    >
      <g opacity={props.muted === false ? 1 : 0.6} class="[[data-color-scheme=dark]_&]:opacity-100">
        <g mask={props.fade === false ? undefined : `url(#${mask})`}>
          <g
            opacity={props.muted === false ? 1 : 0.16 * 0.7}
            fill={props.outline ? "none" : "currentColor"}
            stroke={props.outline ? "currentColor" : undefined}
            stroke-width={props.outline ? 1 : undefined}
            fill-rule="evenodd"
          >
            <For each={MARKOV_WORDMARK.letters}>
              {(letter) => <path pathLength={props.outline ? 1 : undefined} d={letter.d} />}
            </For>
            <path
              pathLength={props.outline ? 1 : undefined}
              d={MARKOV_WORDMARK.dot}
              fill={props.outline ? "none" : "var(--markov-accent, #5a876c)"}
              stroke={props.outline ? "var(--markov-accent, #5a876c)" : undefined}
            />
          </g>
        </g>
      </g>
      <Show when={props.fade !== false}>
        <defs>
          <mask id={mask} style="mask-type:alpha" maskUnits="userSpaceOnUse" x="0" y="0" width={width} height={height}>
            <rect width={width} height={height} fill={`url(#${maskGradient})`} />
          </mask>
          <linearGradient
            id={maskGradient}
            x1={width / 2}
            y1={height / 2}
            x2={width / 2}
            y2={height}
            gradientUnits="userSpaceOnUse"
          >
            <stop stop-color="white" stop-opacity="0.7" />
            <stop offset="1" stop-color="white" stop-opacity="0" />
          </linearGradient>
        </defs>
      </Show>
    </svg>
  )
}
