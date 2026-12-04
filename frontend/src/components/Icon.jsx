const shapes = {
  route: <><path d="M8 6h8a3 3 0 0 1 0 6h-8a3 3 0 0 0 0 6h8" /><circle cx="6" cy="6" r="2" /><circle cx="18" cy="18" r="2" /></>,
  pin: <><path d="M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0Z" /><circle cx="12" cy="10" r="2.5" /></>,
  car: <><path d="m5 11 1.5-4.2A2 2 0 0 1 8.4 5.5h7.2a2 2 0 0 1 1.9 1.3L19 11" /><path d="M4 11h16v7H4zM4 14H2v3h2m16-3h2v3h-2" /><circle cx="7.5" cy="18" r="1" /><circle cx="16.5" cy="18" r="1" /></>,
  motorcycle: <><circle cx="6" cy="16" r="3" /><circle cx="18" cy="16" r="3" /><path d="m6 16 3-6h4l3 6m-7-6-2-2H5m7 2 3-2 2 2m-5 0h3" /></>,
  bus: <><rect x="5" y="3" width="14" height="17" rx="3" /><path d="M5 12h14M8 7h8M8 16h.01M16 16h.01M8 20v1m8-1v1" /></>,
  bicycle: <><circle cx="6" cy="16" r="3" /><circle cx="18" cy="16" r="3" /><path d="m6 16 4-7 4 7H6Zm4-7h4m-2 0 4 7" /></>,
  walking: <><circle cx="13" cy="4" r="2" /><path d="m11 9 3-2 2 3-2 3 2 6m-5-9-2 5-4 3m8-7-4 3-1 5" /></>,
  shop: <><path d="M4 10v10h16V10M3 10l2-6h14l2 6" /><path d="M3 10a3 3 0 0 0 6 0 3 3 0 0 0 6 0 3 3 0 0 0 6 0M9 20v-5h6v5" /></>,
  hospital: <><path d="M4 21V5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v16M2 21h20" /><path d="M12 7v6m-3-3h6M9 21v-4h6v4" /></>,
  market: <><path d="M4 9h16l-1 11H5L4 9Z" /><path d="M3 9 6 4h12l3 5M8 9v2m4-2v2m4-2v2m-9 5h6" /></>,
  parking: <><path d="M6 21V3h7a6 6 0 0 1 0 12H6" /><path d="M10 11h3a2 2 0 1 0 0-4h-3z" /></>,
  swap: <><path d="M7 3v18m0-18 4 4M7 3 3 7m14 14V3m0 18-4-4m4 4 4-4" /></>,
  arrow: <><path d="M5 12h14m-6-6 6 6-6 6" /></>,
  edit: <><path d="M12 20h9" /><path d="m16.5 3.5 4 4L8 20l-5 1 1-5Z" /></>,
  search: <><circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" /></>,
  clock: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>,
  distance: <><path d="M5 19 19 5M7 5h12v12" /><circle cx="5" cy="19" r="2" /><circle cx="19" cy="5" r="2" /></>,
  check: <path d="m5 12 4 4L19 6" />,
  info: <><circle cx="12" cy="12" r="9" /><path d="M12 11v5m0-8h.01" /></>,
};

export default function Icon({ name, size = 18, strokeWidth = 1.8, ...props }) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      focusable="false"
      {...props}
    >
      {shapes[name] ?? shapes.route}
    </svg>
  );
}
