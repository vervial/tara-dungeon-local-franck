// Small original SVG silhouettes; presentation only, never game metadata.
const shapes={
 Warrior:'<path d="M20 11H44L47 28 42 51H22L17 28Z" fill="#9da5a1"/><path d="M22 24H42M32 12V32" stroke="#343e3b" stroke-width="4"/><path d="M52 8V49M44 35H60" stroke="#e0c98c" stroke-width="4"/><path d="M15 31 5 35V49L15 57 24 49V35Z" fill="#9a6552"/>',
 Ranger:'<path d="M16 49 22 27Q32 0 42 27L48 49Z" fill="#54795f"/><path d="M25 25Q32 17 39 25L36 36H28Z" fill="#e1c28b"/><path d="M45 14Q64 32 45 53M45 14V53M40 34H58" fill="none" stroke="#d9b870" stroke-width="3"/>',
 'Goblin scout':'<path d="m12 17 15 6h10l15-6-9 17-4 16H25l-4-16Z" fill="#8da66b"/><path d="m23 29 6 3m6 0 6-3" stroke="#211f18" stroke-width="4"/><path d="m27 42 5-4 5 4" fill="#eee0b2"/>',
 'Crypt guard':'<path d="M20 11H44L49 29 44 51H20L15 29Z" fill="#9da5a1"/><path d="M19 25H45M32 12V45" stroke="#333c3a" stroke-width="5"/><path d="M14 37 5 31V49L14 56 23 49V31Z" fill="#b39460"/>',
 'Ash spider':'<g fill="none" stroke="#a97c9e" stroke-width="4"><path d="m27 28-13-14-8 3m21 16L10 27l-7 5m24 6L10 42l-4 11m31-25 13-14 8 3m-21 16 17-6 7 5m-24 6 17 4 4 11"/></g><ellipse cx="32" cy="34" rx="12" ry="17" fill="#775a79"/><circle cx="28" cy="26" r="3" fill="#edcf91"/><circle cx="36" cy="26" r="3" fill="#edcf91"/>',
 'Bone archer':'<path d="M24 28H39L37 36H26Z M31 34V56M22 43H42" stroke="#d3c8aa" stroke-width="5"/><circle cx="32" cy="20" r="12" fill="#d3c8aa"/><path d="M26 18v5m12-5v5M49 11Q66 33 49 55V11" stroke="#514b3b" stroke-width="4" fill="none"/>',
 'The Warden':'<path d="M15 51 22 27H42L50 51Z" fill="#834e50"/><path d="m20 11 8 6 4-11 5 11 8-6-3 19H23Z" fill="#d2ad60"/><path d="M24 30H41L37 40H28Z" fill="#a9a6a0"/><path d="M51 24V55M44 34H58" stroke="#ded2ac" stroke-width="4"/>'
};
export function portrait(name){const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 64 64');svg.setAttribute('class','portrait');svg.setAttribute('aria-hidden','true');svg.innerHTML=shapes[name]||'<circle cx="32" cy="32" r="22" fill="#8d8265"/><path d="M22 25h6m8 0h6M24 43h16" stroke="#232a25" stroke-width="5"/>';return svg;}
