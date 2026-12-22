import type { ReactElement } from 'react';
import { render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

export const renderWithRouter = (ui: ReactElement) =>
  render(ui, { wrapper: MemoryRouter });
