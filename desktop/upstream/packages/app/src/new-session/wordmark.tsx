import { type Accessor, For } from "solid-js"
import { MARKOV_WORDMARK } from "@opencode/ui/markov-brand"
import type { WordmarkEvent, WordmarkState } from "./wordmark-machine"
import "./wordmark.css"

/** The brick breaker's ball. MarkovStudio's static wordmark never starts the game, but the type stays shared. */
export type LodgerBall = {
  radius: () => number
  at: () => { x: number; y: number }
  place: (
    x: number,
    y: number,
    pose: { look: number; lookAngle: number; stretch: number; angle: number; squint: number; curl: number },
  ) => void
  blink: () => void
  done: () => void
}

/**
 * Reserves the wordmark's space on the new session page and shows the static MarkovStudio wordmark. The
 * upstream pin board and its game stay closed: no wordmark event is ever sent, so `state` stays where it began.
 */
export function NewSessionWordmark(props: {
  ref: (element: HTMLDivElement) => void
  state?: Accessor<WordmarkState>
  onEvent?: (event: WordmarkEvent) => void
  play?: boolean
  sound?: () => boolean
}) {
  const { width, height } = MARKOV_WORDMARK

  return (
    <div
      data-component="new-session-wordmark"
      aria-hidden="true"
      class="pointer-events-none mx-auto w-full max-w-[720px] text-v2-background-bg-inverse"
    >
      <div
        ref={(element) => props.ref(element)}
        data-slot="wordmark-box"
        class="relative mx-auto w-3/5"
        style={{ "aspect-ratio": `${width} / ${height}` }}
      >
        <svg viewBox={`0 0 ${width} ${height}`} fill="none" class="block size-full overflow-visible">
          <g fill-rule="evenodd">
            <For each={MARKOV_WORDMARK.letters}>
              {(letter) => (
                <g class="opacity-[0.22]">
                  {"counter" in letter && <path d={letter.counter} fill="var(--icon-weak-base)" />}
                  <path d={letter.d} fill="var(--icon-base)" />
                </g>
              )}
            </For>
            <path d={MARKOV_WORDMARK.dot} fill="var(--markov-accent, #5a876c)" />
          </g>
        </svg>
      </div>
    </div>
  )
}
