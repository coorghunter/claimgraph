import Link from "next/link";
import {
  ArrowLeft,
  ArrowRight,
  type LucideIcon,
  Sparkles,
} from "lucide-react";

export function ModulePlaceholder({
  title,
  description,
  icon: Icon,
}: {
  title: string;
  description: string;
  icon: LucideIcon;
}) {
  return (
    <section className="flex min-h-[calc(100vh-150px)] items-center justify-center">
      <div className="max-w-lg text-center">
        <div className="mx-auto flex size-[68px] items-center justify-center rounded-2xl border border-[#dce9e9] bg-[#edf7f6] text-[#25877f] shadow-sm">
          <Icon size={29} strokeWidth={1.7} />
        </div>
        <p className="mt-6 inline-flex items-center gap-1.5 rounded-full bg-[#f0f3f7] px-3 py-1 text-[10px] font-bold uppercase tracking-[0.12em] text-slate-500">
          <Sparkles size={12} />
          Workspace module
        </p>
        <h2 className="mt-4 text-3xl font-semibold tracking-[-0.04em] text-ink">
          {title}
        </h2>
        <p className="mx-auto mt-3 max-w-md text-sm leading-6 text-muted">
          {description}
        </p>
        <div className="mt-7 flex flex-wrap justify-center gap-3">
          <Link
            href="/"
            className="inline-flex h-10 items-center gap-2 rounded-lg border border-line bg-white px-4 text-xs font-semibold text-slate-600 shadow-sm hover:bg-slate-50"
          >
            <ArrowLeft size={14} />
            Back to overview
          </Link>
          <Link
            href="/login"
            className="inline-flex h-10 items-center gap-2 rounded-lg bg-[#168c84] px-4 text-xs font-semibold text-white shadow-sm hover:bg-[#117a73]"
          >
            Connect account
            <ArrowRight size={14} />
          </Link>
        </div>
        <p className="mt-6 text-[11px] text-slate-400">
          This section is a navigation placeholder; claim workflows are not yet
          connected.
        </p>
      </div>
    </section>
  );
}
