import { describe, it, expect } from 'vitest'
import { render, screen } from '../../test/test-utils'
import OwnerCheckBadge from './OwnerCheckBadge'

const base = { status: 'found' as const, account_number: '100', owner_name: 'Ali Valiyev' }

describe('OwnerCheckBadge', () => {
  it('показывает номер, только если он совпал с телефоном владельца', () => {
    const { rerender } = render(<OwnerCheckBadge check={{ ...base, phone_match: '+998901234567' }} />)
    expect(screen.getByText(/совпадает с телефоном владельца: \+998901234567/)).toBeInTheDocument()

    rerender(<OwnerCheckBadge check={{ ...base, phone_match: null }} />)
    expect(screen.queryByText(/совпадает/)).not.toBeInTheDocument()
  })
})
