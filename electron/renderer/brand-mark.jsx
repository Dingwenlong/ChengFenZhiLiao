import React from 'react';

export default function BrandMark({running}) {
  const label = running ? '无人值守外呼进行中' : undefined;
  return <span className="brand-mark" data-running={running} title={label}>
    <svg className="brand-wave" viewBox="0 0 36 36" width="34" height="34"
      role={running?'img':undefined} aria-hidden={!running} aria-label={label} focusable="false">
      <rect width="36" height="36" rx="10" fill="currentColor"/>
      <g className="brand-wave-bars">
        {[8,15,24,17,9].map((h,i)=><rect key={i} x={6.5+i*5} y={(36-h)/2} width="3" height={h}
          rx="1.5" fill={i===0||i===4?'#a3e9ff':'white'}/>)}
      </g>
    </svg>
  </span>;
}
