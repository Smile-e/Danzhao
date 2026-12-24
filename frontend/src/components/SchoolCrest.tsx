import React from 'react';

interface SchoolCrestProps {
  logoUrl?: string;
  size?: number;
  className?: string;
}

export const SchoolCrest: React.FC<SchoolCrestProps> = ({ logoUrl, size = 34, className = '' }) => {
  const radius = Math.max(8, Math.round(size * 0.26));
  if (logoUrl && logoUrl.startsWith('data:image/')) {
    return (
      <div
        className={`flex items-center justify-center overflow-hidden bg-white shrink-0 ${className}`}
        style={{
          width: size,
          height: size,
          borderRadius: radius,
          border: '1px solid rgba(0, 0, 0, 0.08)',
          boxShadow: '0 1px 3px rgba(0, 0, 0, 0.06)',
        }}
      >
        <img src={logoUrl} alt="学校校徽" className="w-full h-full object-contain p-0.5" />
      </div>
    );
  }
  return (
    <div
      className={`flex items-center justify-center shrink-0 text-white ${className}`}
      style={{
        width: size,
        height: size,
        borderRadius: radius,
        background: 'linear-gradient(180deg, #2c2c2e 0%, #1d1d1f 100%)',
        boxShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.16), 0 2px 6px rgba(0, 0, 0, 0.14)',
      }}
      aria-hidden="true"
    >
      <svg
        width={Math.round(size * 0.58)}
        height={Math.round(size * 0.58)}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M22 10v6M2 10l10-5 10 5-10 5z" />
        <path d="M6 12v5c3 3 9 3 12 0v-5" />
      </svg>
    </div>
  );
};
