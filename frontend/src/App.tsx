import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { MotionProvider } from "@/components/ui/Motion";
import { ToastProvider } from "@/components/ui/Toast";
import { LoginPage } from "@/features/auth/LoginPage";
import { CashierPage } from "@/features/cashier/CashierPage";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      refetchOnWindowFocus: false,
    },
  },
});

export function App() {
  return (
    <MotionProvider>
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <BrowserRouter>
            <Routes>
              <Route path="/" element={<LoginPage />} />
              <Route path="/ui" element={<LoginPage />} />
              <Route path="/ui/" element={<LoginPage />} />
              <Route path="/ui/cashier/*" element={<CashierPage />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </BrowserRouter>
        </ToastProvider>
      </QueryClientProvider>
    </MotionProvider>
  );
}
