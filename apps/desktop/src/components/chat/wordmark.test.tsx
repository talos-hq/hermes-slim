import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { Wordmark } from './wordmark'

describe('Wordmark HiDPI sizing', () => {
  it('sets a bounded --fit-max so wide/HiDPI viewports never explode the wordmark height', () => {
    const { container } = render(<Wordmark text="HERMES AGENT" />)
    const p = container.querySelector('p.wordmark') as HTMLElement | null
    expect(p).not.toBeNull()
    expect(p?.style.getPropertyValue('--fit-max')).toBeTruthy()
  })
})
