const paths = {
  ask: 'M8 10h8M8 14h4M5 21l5-3h8a3 3 0 0 0 3-3V6a3 3 0 0 0-3-3H6a3 3 0 0 0-3 3v9q0 2 2 2.8Z',
  book: 'M12 6q-4-3-10-2v14q6-1 10 2 4-3 10-2V4q-6-1-10 2v14',
  chart: 'M3 20h18M6 16v-5m6 5V4m6 12V8',
  user: 'M4 21a8 7 0 1 1 16 0M12 3a4 4 0 1 0 .001 8A4 4 0 0 0 12 3Z',
  upload: 'M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4M12 15V3m-5 5 5-5 5 5',
  download: 'M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3M12 16V3m-5 8 5 5 5-5',
  logout: 'M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h5M9 12h12m-5-5 5 5-5 5',
  close: 'M6 6l12 12m0-12L6 18',
  pin: 'M12 22s8-7 8-13a8 8 0 0 0-16 0c0 6 8 13 8 13ZM12 6a3 3 0 1 0 .01 6A3 3 0 0 0 12 6Z',
  calendar: 'M6 5h12q3 0 3 3v10q0 3-3 3H6q-3 0-3-3V8q0-3 3-3ZM7 3v4m10-4v4M3 10h18m-13 5h2m4 0h2',
  down: 'm6 9 6 6 6-6',
  next: 'M4 12h16m-7-7 7 7-7 7',
  previous: 'M20 12H4m7-7-7 7 7 7',
  arrow: 'M5 19 19 5M7 5h12v12',
  send: 'M12 20V4m-7 7 7-7 7 7',
  verify: 'M12 2s3 3 8 3v6q0 7-8 11-8-4-8-11V5q5 0 8-3ZM8 12l3 3 5-6',
  document: 'M5 4a2 2 0 0 1 2-2h7l5 5v13a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2ZM13 2v6h6M9 12h6m-6 5h4',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v5l4 2',
  leaf: 'M20 3C14 8 4 3 4 14a7 7 0 0 0 7 6c10 0 10-11 9-17ZM3 22l12-12',
  search: 'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM16 16l5 5',
  filter: 'M4 7h5m4 0h7M4 17h9m4 0h3M9 5h4v4H9zm4 10h4v4h-4z',
  info: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 11v5m0-9v.4',
  plus: 'M12 4v16M4 12h16',
  reload: 'M4 11a8 8 0 1 1 2 7M3 5v6h6',
  check: 'm4 12 5 5L20 6',
  stop: 'M6 6h12v12H6Z',
  lock: 'M6 10h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2ZM8 10V7a4 4 0 0 1 8 0v3m-4 4v3',
}

export type SymbolName = keyof typeof paths

export function Icon({ name, size = 18 }: { name: SymbolName, size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d={paths[name]} />
  </svg>
}
