import React from 'react';
import appIcon from '../icon.ico';

export default function BrandMark({running}) {
  const label = running ? '无人值守外呼进行中' : undefined;
  return (
    <span className="brand-mark" data-running={running} title={label}>
      {running ? (
        <svg className="brand-wave" viewBox="0 0 256 256" width="25" height="25"
          role="img" aria-label={label} focusable="false">
          <rect x="8" y="8" width="241" height="241" rx="52" fill="#fcfbf8"/>
          <g className="brand-wave-bars">
            <rect x="61" y="105" width="18" height="47" rx="9" fill="#6da394"/>
            <rect x="90" y="88" width="18" height="81" rx="9" fill="#1e5649"/>
            <rect x="119" y="63" width="18" height="131" rx="9" fill="#1e5649"/>
            <rect x="148" y="80" width="18" height="97" rx="9" fill="#6da394"/>
            <rect x="177" y="99" width="18" height="59" rx="9" fill="#6da394"/>
          </g>
        </svg>
      ) : <img src={appIcon} width={25} height={25} alt="" draggable={false}/>}
    </span>
  );
}
