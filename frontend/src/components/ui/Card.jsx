import React from 'react';

const variants = {
  default: 'bg-surface border border-border',
  elevated: 'bg-surface-raised border border-border',
  interactive:
    'bg-surface border border-border cursor-pointer transition-colors duration-150 ease-out hover:border-muted/60',
  flush: 'bg-transparent border-0',
};

export default function Card({
  children,
  className = '',
  variant = 'default',
  padding = 'p-3',
  ...props
}) {
  return (
    <div
      className={`rounded-lg overflow-hidden ${variants[variant] ?? variants.default} ${padding} ${className}`}
      {...props}
    >
      {children}
    </div>
  );
}
