import * as Dialog from '@radix-ui/react-dialog'
import { X } from 'lucide-react'

interface ModalProps {
  open: boolean
  onClose: () => void
  title: string
  children: React.ReactNode
  footer?: React.ReactNode
}

/**
 * Radix Dialog 版弹窗：保留原有受控 API（open/onClose/title/footer），
 * 补齐焦点陷阱、Esc 关闭、滚动锁定与 aria 语义。
 */
export default function Modal({ open, onClose, title, children, footer }: ModalProps) {
  return (
    <Dialog.Root open={open} onOpenChange={(next) => { if (!next) onClose() }}>
      <Dialog.Portal>
        <div className="fixed inset-0 z-50 flex items-center justify-center">
          <Dialog.Overlay className="absolute inset-0 bg-black/50 backdrop-blur-sm" />
          <Dialog.Content className="relative mx-4 w-full max-w-lg overflow-hidden rounded-2xl border border-border-primary bg-bg-primary shadow-[0_24px_80px_rgba(20,18,15,0.24)] focus:outline-none">
            <div className="flex items-center justify-between border-b border-border-secondary px-5 py-4">
              <Dialog.Title className="text-[13px] font-semibold">{title}</Dialog.Title>
              <Dialog.Close asChild>
                <button
                  className="text-text-tertiary transition-colors hover:text-text-primary"
                  aria-label="关闭"
                >
                  <X size={18} />
                </button>
              </Dialog.Close>
            </div>

            <div className="px-5 py-5">{children}</div>

            {footer && (
              <div className="flex justify-end gap-2 border-t border-border-secondary bg-bg-secondary/60 px-5 py-3">
                {footer}
              </div>
            )}
          </Dialog.Content>
        </div>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
