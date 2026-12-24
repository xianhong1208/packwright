import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { IsolationStatus } from '../../api/types'

const get = vi.fn()
vi.mock('../../api/client', () => ({ default: { get: (...args: unknown[]) => get(...args) } }))

import BuildIsolation from './BuildIsolation'

function renderWith(status: Partial<IsolationStatus>) {
  get.mockResolvedValue({ data: { mode: 'auto', available: true, problems: [], notices: [], ...status } })
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <BuildIsolation />
    </QueryClientProvider>,
  )
}

describe('BuildIsolation', () => {
  beforeEach(() => get.mockReset())

  it('says that Git builds are isolated and folder builds are not', async () => {
    renderWith({})
    expect(await screen.findByText('On')).toBeInTheDocument()
    expect(screen.getByText(/Builds of a folder on this server run as the service’s account/)).toBeInTheDocument()
    expect(get).toHaveBeenCalledWith('/monitoring/isolation')
  })

  it('names what stands in the way', async () => {
    renderWith({ available: false, problems: ['A build account can open /srv/.env'], notices: ['Builds do not read ~/.npmrc'] })
    expect(await screen.findByText('Off')).toBeInTheDocument()
    expect(screen.getByText('A build account can open /srv/.env')).toBeInTheDocument()
    expect(screen.getByText('Builds do not read ~/.npmrc')).toBeInTheDocument()
  })

  it('says that required isolation stops every build when it is not possible', async () => {
    renderWith({ mode: 'required', available: false })
    expect(await screen.findByText(/no build starts until this is fixed/)).toBeInTheDocument()
  })
})
