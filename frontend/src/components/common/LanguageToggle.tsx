import { useLanguage } from '@/i18n';
import { cn } from '@/lib/cn';
import { Globe } from 'lucide-react';

interface LanguageToggleProps {
  className?: string;
  showIcon?: boolean;
}

export function LanguageToggle({ className, showIcon = false }: LanguageToggleProps) {
  const { language, setLanguage } = useLanguage();

  return (
    <div
      className={cn(
        'inline-flex items-center rounded-lg border border-border bg-surface p-0.5',
        className,
      )}
      role="group"
      aria-label="Language selection"
    >
      {showIcon && (
        <Globe
          className="ml-1.5 mr-1 h-3.5 w-3.5 text-secondary-400 hidden sm:block"
          aria-hidden="true"
        />
      )}
      <button
        type="button"
        onClick={() => setLanguage('en')}
        className={cn(
          'flex items-center justify-center rounded-[6px] px-2 py-1 text-[11px] font-semibold transition-colors min-h-[34px] min-w-[34px]',
          language === 'en'
            ? 'bg-primary-700 text-white font-bold'
            : 'text-secondary-600 hover:text-secondary-900 hover:bg-secondary-50',
        )}
        aria-pressed={language === 'en'}
      >
        EN
      </button>
      <button
        type="button"
        onClick={() => setLanguage('ta')}
        className={cn(
          'flex items-center justify-center rounded-[6px] px-2 py-1 text-[11px] font-semibold transition-colors min-h-[34px] min-w-[38px]',
          language === 'ta'
            ? 'bg-primary-700 text-white font-bold'
            : 'text-secondary-600 hover:text-secondary-900 hover:bg-secondary-50',
        )}
        aria-pressed={language === 'ta'}
      >
        தமிழ்
      </button>
    </div>
  );
}
