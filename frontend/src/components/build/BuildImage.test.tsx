import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { BuildImage as Image, PushOutcome } from '../../api/types'

const api = vi.hoisted(() => ({ getImage: vi.fn(), pushImage: vi.fn() }))
vi.mock('../../api/client', () => ({ taskApi: api }))

import BuildImage from './BuildImage'

const ready: Image = { image: 'ghcr.io/acme/shop', can_push: true, pushing: false, suggested_tag: '1.2.0', last: null }
const done: PushOutcome = {
  ok: true, tag: '1.2.0', by: 'tony', at: '2026-12-23T08:00:00+00:00', image: 'ghcr.io/acme/shop:1.2.0',
  digest: 'sha256:ab', latest: false, latest_note: null, error: null,
}

function show(image: Image) {
  api.getImage.mockResolvedValue(image)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}><BuildImage taskId="t1" /></QueryClientProvider>)
}

beforeEach(() => { api.getImage.mockReset(); api.pushImage.mockReset() })

describe('Image of a build', () => {
  it('is pushed under the version, or another tag', async () => {
    api.pushImage.mockResolvedValue({ ...ready, pushing: true })
    show(ready)
    const tag = await screen.findByLabelText('Image tag to push')
    expect(tag).toHaveValue('1.2.0')
    fireEvent.change(tag, { target: { value: '1.2.0-test ' } })
    fireEvent.click(screen.getByRole('button', { name: /Push/ }))
    await waitFor(() => expect(api.pushImage).toHaveBeenCalledWith('t1', '1.2.0-test'))
    expect(await screen.findByRole('status')).toHaveTextContent('Pushing')
    expect(screen.queryByRole('button', { name: /Push/ })).not.toBeInTheDocument()
  })

  it('says how to pull it and why latest was left alone', async () => {
    show({ ...ready, last: { ...done, latest_note: 'the registry has 2.0.0, which is newer' } })
    expect(await screen.findByText('docker pull ghcr.io/acme/shop:1.2.0')).toBeInTheDocument()
    expect(screen.getByText(/2\.0\.0, which is newer/)).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('says why it was not pushed and offers another attempt', async () => {
    show({ ...ready, last: { ...done, ok: false, image: null, error: 'HTTP 401, the token was refused' } })
    expect(await screen.findByText(/HTTP 401, the token was refused/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Push/ })).toBeEnabled()
  })

  it('offers nothing to someone who may not push, and is absent without a registry', async () => {
    const { unmount } = show({ ...ready, can_push: false })
    expect(await screen.findByText('Not pushed.')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    unmount()
    api.getImage.mockClear()
    const { container } = show({ ...ready, image: null, can_push: false })
    await waitFor(() => expect(api.getImage).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })
})
