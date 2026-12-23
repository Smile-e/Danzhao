import React from 'react';

interface SchoolCrestProps {
  logoUrl?: string;
  size?: number;
  className?: string;
}

export const SchoolCrest: React.FC<SchoolCrestProps> = ({ logoUrl, size = 34, className = '' }) => {
  if (logoUrl && logoUrl.startsWith('data:image/')) {
    return (
      <div
        className={`flex items-center justify-center rounded-lg overflow-hidden bg-white border border-gray-200 shrink-0 ${className}`}
        style={{ width: size, height: size }}
      >
        <img src={logoUrl} alt="学校校徽" className="w-full h-full object-contain p-0.5" />
      </div>
    );
  }
  return (
    <div
      className={`flex items-center justify-center rounded-lg shrink-0 bg-[#111827] text-white ${className}`}
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      <svg
        width={Math.round(size * 0.62)}
        height={Math.round(size * 0.62)}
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
