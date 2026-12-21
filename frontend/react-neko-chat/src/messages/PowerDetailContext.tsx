import { createContext, useContext } from 'react';
import type { PowerDetailRef } from '../message-schema';

export type OpenPowerDetailHandler = (ref: PowerDetailRef) => void;

export const PowerDetailContext = createContext<OpenPowerDetailHandler | undefined>(undefined);

export function usePowerDetailOpener(explicit?: OpenPowerDetailHandler): OpenPowerDetailHandler | undefined {
  const fromContext = useContext(PowerDetailContext);
  return explicit ?? fromContext;
}
