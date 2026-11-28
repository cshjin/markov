import { type ComponentProps, For } from "solid-js"
import { MARKOV_MARK, MARKOV_WORDMARK } from "./markov-brand"

/** The Markov mark. */
export const Mark = (props: { class?: string }) => {
  return (
    <svg
      data-component="logo-mark"
      classList={{ [props.class ?? ""]: !!props.class }}
      viewBox="0 0 64 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
    >
      <rect data-slot="logo-logo-mark-shadow" width="64" height="64" rx="17" fill={MARKOV_MARK.background} />
      <path
        data-slot="logo-logo-mark-o"
        d={MARKOV_MARK.path}
        stroke={MARKOV_MARK.stroke}
        stroke-width="6"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
      <circle cx="49" cy="20" r="5" fill={MARKOV_MARK.accent} />
    </svg>
  )
}

/** The startup mark; it pulses while the window loads. */
export const Splash = (props: Pick<ComponentProps<"svg">, "ref" | "class">) => {
  return (
    <svg
      ref={props.ref}
      data-component="logo-splash"
      classList={{ [props.class ?? ""]: !!props.class }}
      viewBox="0 0 64 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
    >
      <rect width="64" height="64" rx="17" fill={MARKOV_MARK.background} />
      <path
        d={MARKOV_MARK.path}
        stroke={MARKOV_MARK.stroke}
        stroke-width="6"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
      <circle cx="49" cy="20" r="5" fill={MARKOV_MARK.accent} />
    </svg>
  )
}

/** The pixel "markov." wordmark in theme icon colors. */
export const Logo = (props: { class?: string }) => {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox={`0 0 ${MARKOV_WORDMARK.width} ${MARKOV_WORDMARK.height}`}
      fill="none"
      classList={{ [props.class ?? ""]: !!props.class }}
    >
      <g fill-rule="evenodd">
        <For each={MARKOV_WORDMARK.letters}>
          {(letter) => (
            <>
              {"counter" in letter && <path d={letter.counter} fill="var(--icon-weak-base)" />}
              <path d={letter.d} fill="var(--icon-strong-base)" />
            </>
          )}
        </For>
        <path d={MARKOV_WORDMARK.dot} fill="var(--markov-accent, #5a876c)" />
      </g>
    </svg>
  )
}
