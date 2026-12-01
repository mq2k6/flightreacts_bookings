import { useState } from "react";
import {
  PaymentElement,
  useElements,
  useStripe,
} from "@stripe/react-stripe-js";

interface Props {
  onSuccess: () => Promise<void>;
}

export default function StripeCheckout({ onSuccess }: Props) {
  const stripe = useStripe();
  const elements = useElements();

  const [processing, setProcessing] = useState(false);
  const [error, setError] = useState("");

  async function handlePayment(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();

    if (!stripe || !elements) return;

    setProcessing(true);
    setError("");

    const result = await stripe.confirmPayment({
      elements,
      redirect: "if_required",
    });

    if (result.error) {
      setError(result.error.message || "Payment failed.");
      setProcessing(false);
      return;
    }

    if (result.paymentIntent?.status !== "succeeded") {
      setError("Payment was not completed.");
      setProcessing(false);
      return;
    }

    try {
      await onSuccess();
    } catch (err) {
      console.error(err);
      setError("Payment succeeded, but booking confirmation failed. Contact support.");
    } finally {
      setProcessing(false);
    }
  }

  return (
    <form onSubmit={handlePayment} className="flex flex-col gap-3 w-full">
      <PaymentElement />

      {error && (
        <p className="text-red-600 text-xs">{error}</p>
      )}

      <button
        type="submit"
        disabled={!stripe || processing}
        className="rounded bg-[#5C339E] px-4 py-2 text-xs font-bold text-white disabled:opacity-50"
      >
        {processing ? "Processing..." : "Confirm & Pay"}
      </button>
    </form>
  );
}