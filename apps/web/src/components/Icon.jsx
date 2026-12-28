import React from 'react'

// 内联 SVG 图标：stroke 跟随 currentColor，替代 emoji。
const PATHS = {
  today: <><rect x="3.5" y="5" width="17" height="15.5" rx="2.5" /><path d="M3.5 9.5h17M8 3v3.5M16 3v3.5" /><path d="m9 14.5 2.2 2.2L15.5 12" /></>,
  goal: <><circle cx="12" cy="12" r="8.5" /><circle cx="12" cy="12" r="4.5" /><circle cx="12" cy="12" r="1" fill="currentColor" stroke="none" /></>,
  board: <><rect x="3.5" y="4" width="17" height="16" rx="2.5" /><path d="M9.2 4v16M14.8 4v16" /></>,
  records: <><path d="M4.5 19.5 5.6 15 16.4 4.2a1.8 1.8 0 0 1 2.6 0l.8.8a1.8 1.8 0 0 1 0 2.6L9 18.4l-4.5 1.1Z" /><path d="m14.8 5.8 3.4 3.4" /></>,
  knowledge: <><path d="M4.5 5.5A2 2 0 0 1 6.5 3.5H19v15H6.5a2 2 0 0 0-2 2v-15Z" /><path d="M4.5 20.5a2 2 0 0 0 2 2H19v-4" /><path d="M8.5 8h7" /></>,
  history: <path d="M3.5 5v5h5M3.6 10A8.6 8.6 0 1 1 5 17.5M12 7.5v5l3.3 2" />,
  timeline: <><circle cx="12" cy="12" r="8.5" /><path d="M12 7v5l3.2 2.2" /></>,
  stats: <><path d="M4 20h16" /><rect x="6" y="11" width="3.4" height="6" rx="1" /><rect x="11" y="7" width="3.4" height="10" rx="1" /><rect x="16" y="13" width="3.4" height="4" rx="1" /></>,
  projections: <><circle cx="12" cy="12" r="8.5" /><path d="m15.5 8.5-2.2 5.3-5.3 2.2 2.2-5.3 5.3-2.2Z" /></>,
  settings: <><circle cx="12" cy="12" r="3" /><path d="M19 12a7 7 0 0 0-.14-1.4l2-1.55-1.9-3.3-2.35.95a7 7 0 0 0-2.42-1.4L13.8 2.8h-3.6l-.39 2.5a7 7 0 0 0-2.42 1.4l-2.35-.95-1.9 3.3 2 1.55a7 7 0 0 0 0 2.8l-2 1.55 1.9 3.3 2.35-.95a7 7 0 0 0 2.42 1.4l.39 2.5h3.6l.39-2.5a7 7 0 0 0 2.42-1.4l2.35.95 1.9-3.3-2-1.55A7 7 0 0 0 19 12Z" /></>,
  users: <><circle cx="9" cy="8.5" r="3.5" /><path d="M3.5 19.5a5.5 5.5 0 0 1 11 0" /><path d="M16 5.6a3.5 3.5 0 0 1 0 5.8M17.5 14.6a5.5 5.5 0 0 1 3 4.9" /></>,
  briefcase: <><rect x="3.5" y="7.5" width="17" height="12" rx="2.5" /><path d="M9 7.5V6a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v1.5M3.5 12.5h17" /></>,
  moon: <><path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5Z" /></>,
  utensils: <><path d="M6 3.5v6.5a2.5 2.5 0 0 0 5 0V3.5M8.5 12.5v8" /><path d="M16.5 3.5c-1.7 1.2-2.5 3-2.5 5 0 1.9 1 3 2.5 3v8.5M16.5 3.5c1.7 1.2 2.5 3 2.5 5 0 1.9-1 3-2.5 3" /></>,
  book: <><path d="M12 6.5c-1.6-1.4-3.9-2-6.5-2v13c2.6 0 4.9.6 6.5 2 1.6-1.4 3.9-2 6.5-2v-13c-2.6 0-4.9.6-6.5 2Z" /><path d="M12 6.5v13" /></>,
  activity: <><path d="M3.5 12h4l2.5-6.5 4 13L16.5 12h4" /></>,
  friends: <><circle cx="8.5" cy="9" r="3.2" /><circle cx="16.5" cy="10.5" r="2.6" /><path d="M3.5 19.5a5 5 0 0 1 10 0M14.5 19.5a4.4 4.4 0 0 1 6-4" /></>,
  plus: <><path d="M12 5v14M5 12h14" /></>,
  close: <><path d="m6 6 12 12M18 6 6 18" /></>,
  check: <><path d="m5 12.5 4.5 4.5L19 7.5" /></>,
  chevronDown: <><path d="m6 9.5 6 6 6-6" /></>,
  chevronRight: <><path d="m9.5 6 6 6-6 6" /></>,
  chevronLeft: <><path d="m14.5 6-6 6 6 6" /></>,
  search: <><circle cx="11" cy="11" r="6.5" /><path d="m16 16 4.5 4.5" /></>,
  lock: <><rect x="5.5" y="10.5" width="13" height="9.5" rx="2.5" /><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5" /></>,
  sparkle: <><path d="M12 4.5 13.8 10 19 12l-5.2 2L12 19.5 10.2 14 5 12l5.2-2 1.8-5.5Z" /><path d="M18.5 4.5 19 6l1.5.5L19 7l-.5 1.5L18 7l-1.5-.5L18 6l.5-1.5Z" /></>,
  download: <><path d="M12 4v10m0 0 4-4m-4 4-4-4" /><path d="M4.5 16.5v2a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-2" /></>,
  paperclip: <><path d="m20 11.5-7.8 7.8a5 5 0 0 1-7-7l8.5-8.5a3.4 3.4 0 0 1 4.8 4.8l-8.5 8.5a1.8 1.8 0 0 1-2.6-2.6l7.8-7.7" /></>,
  trash: <><path d="M4.5 6.5h15M9.5 6.5V5a1.5 1.5 0 0 1 1.5-1.5h2A1.5 1.5 0 0 1 14.5 5v1.5" /><path d="M6.5 6.5 7.4 19a2 2 0 0 0 2 1.9h5.2a2 2 0 0 0 2-1.9l.9-12.5" /><path d="M10 10.5v6M14 10.5v6" /></>,
  dots: <><circle cx="5.5" cy="12" r="1.4" fill="currentColor" stroke="none" /><circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none" /><circle cx="18.5" cy="12" r="1.4" fill="currentColor" stroke="none" /></>,
  edit: <><path d="M4.5 19.5 5.6 15 16.4 4.2a1.8 1.8 0 0 1 2.6 0l.8.8a1.8 1.8 0 0 1 0 2.6L9 18.4l-4.5 1.1Z" /></>,
  undo: <><path d="M8.5 5 4.5 9l4 4" /><path d="M4.5 9H14a5.5 5.5 0 1 1 0 11H9" /></>,
  alert: <><path d="M12 4 21 19.5H3L12 4Z" /><path d="M12 10v4.2M12 17.1v.1" /></>,
  info: <><circle cx="12" cy="12" r="8.5" /><path d="M12 11v5.5M12 7.8v.1" /></>,
  eye: <><path d="M3.5 12S6.5 6.5 12 6.5 20.5 12 20.5 12 17.5 17.5 12 17.5 3.5 12 3.5 12Z" /><circle cx="12" cy="12" r="2.6" /></>,
  bell: <><path d="M6 16v-5a6 6 0 0 1 12 0v5l1.5 2.5h-15L6 16Z" /><path d="M10 19.5a2 2 0 0 0 4 0" /></>,
  calendar: <><rect x="3.5" y="5" width="17" height="15.5" rx="2.5" /><path d="M3.5 9.5h17M8 3v3.5M16 3v3.5" /></>,
  flame: <><path d="M12 3.5c.5 3-1 4.5-2.5 6C8 11 7.5 12.5 7.5 14a4.5 4.5 0 0 0 9 0c0-1.3-.4-2.4-1.2-3.4-.6 1-1.3 1.4-1.3 1.4.4-2.6-.3-6-2-8.5Z" /></>,
  sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M18.7 5.3l-2.1 2.1M7.4 16.6l-2.1 2.1" /></>,
  flag: <><path d="M5.5 20.5V4.5" /><path d="M5.5 5h11l-2 3.5 2 3.5h-11" /></>,
}

export function Icon({ name, size = 18, className = '', label }) {
  const path = PATHS[name]
  if (!path) return null
  return (
    <svg className={`icon ${className}`} width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"
      aria-hidden={label ? undefined : true} role={label ? 'img' : undefined}
      aria-label={label} focusable="false">
      {path}
    </svg>
  )
}
