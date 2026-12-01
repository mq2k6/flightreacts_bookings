import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { getUserId } from "../utils/auth";
import { loadStripe } from "@stripe/stripe-js";
import { Elements } from "@stripe/react-stripe-js";
import StripeCheckout from "../components/StripeCheckout";

type Tier = "premium" | "standard" | "economy";

interface Seat {
  id: number;
  seat_no: string;
  tier: Tier;
  fare_cents: number;
  taken: boolean;
}

interface FlightInfo {
  id: number;
  flight_no: string;
  from_code: string;
  from_timezone: string;
  to_code: string;
  depart_at: string;
  fares_cents: Record<Tier, number>;
  seats: Seat[];
}

interface Traveler {
  full_name: string;
  passport_no: string;
  bag: boolean;
}

const stripePromise = loadStripe(
  import.meta.env.VITE_STRIPE_PUBLISHABLE_KEY
);

const TAX_PERCENT = 13; // must match BOOKING_TAX_PERCENT in main.py
const BAG_PRICE = 15; // cents, matches BOOKING_BAG_CENTS in main.py

const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

const money = (cents: number) =>
  cents % 100 === 0 ? `$${cents }` : `$${(cents ).toFixed(2)}`;

// Integer math so the frontend and backend always round the same way
const taxFor = (fareCents: number) =>
  Math.floor((fareCents * TAX_PERCENT + 50) / 100);



function formatDate(iso: string, tz: string) {
  return new Date(iso).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: tz,
  });
}

function formatTime(iso: string, tz: string) {
  return new Date(iso).toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
    timeZone: tz,
  });
}


const inputClass =
  "py-[7px] px-2 rounded border border-[#D1C7EB] bg-white w-full text-[#2E2E2E] font-inter text-[11px] outline-none focus:border-[#5C339E]";

export default function Confirm_Booking() {
  const { id } = useParams<{ id: string }>();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const userId = getUserId();
  const [flight, setFlight] = useState<FlightInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [submitError, setSubmitError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [travelers, setTravelers] = useState<Record<string, Traveler>>({});
  const [clientSecret, setClientSecret] = useState("");
  const [paymentIntentId, setPaymentIntentId] = useState("");
  const requestedSeatNos = useMemo(
    () => (searchParams.get("seats") ?? "").split(",").filter(Boolean),
    [searchParams]
  );
  const [returnFlight, setReturnFlight] = useState<FlightInfo | null>(null);

  const returnFlightId = searchParams.get("return_flight_id");

  const requestedReturnSeatNos = useMemo(
    () => (searchParams.get("return_seats") ?? "").split(",").filter(Boolean),
    [searchParams]
  );

  const isRoundTrip = Boolean(returnFlightId);

  useEffect(() => {
  async function loadFlight() {
    const token = localStorage.getItem("token");

    if (!token) {
      navigate("/login");
      return;
    }

    if (!id) {
      setError("Invalid flight ID.");
      setLoading(false);
      return;
    }

    try {
      // Load outbound flight.
      const outboundResponse = await fetch(
        `http://localhost:8000/flights/${id}`,
        {
          headers: { Authorization: `Bearer ${token}` },
        }
      );

      if (outboundResponse.status === 401) {
        handleLogout();
        return;
      }

      if (!outboundResponse.ok) {
        throw new Error(
          outboundResponse.status === 404
            ? "Outbound flight not found."
            : "Unable to load outbound flight."
        );
      }

      const outboundData = await outboundResponse.json();

      const formattedOutbound: FlightInfo = {
        ...outboundData,
        seats: outboundData.seats.map((seat: any) => ({
          id: seat.id,
          seat_no: seat.seat_no,
          tier: seat.tier,
          taken: !seat.available,
          fare_cents: outboundData.fares_cents[seat.tier],
        })),
      };

      setFlight(formattedOutbound);

      // Load return flight if this is a round-trip booking.
      if (returnFlightId) {
        const returnResponse = await fetch(
          `http://localhost:8000/flights/${returnFlightId}`,
          {
            headers: { Authorization: `Bearer ${token}` },
          }
        );

        if (returnResponse.status === 401) {
          handleLogout();
          return;
        }

        if (!returnResponse.ok) {
          throw new Error(
            returnResponse.status === 404
              ? "Return flight not found."
              : "Unable to load return flight."
          );
        }

        const returnData = await returnResponse.json();

        const formattedReturn: FlightInfo = {
          ...returnData,
          seats: returnData.seats.map((seat: any) => ({
            id: seat.id,
            seat_no: seat.seat_no,
            tier: seat.tier,
            taken: !seat.available,
            fare_cents: returnData.fares_cents[seat.tier],
          })),
        };

        setReturnFlight(formattedReturn);
      }
    } catch (err) {
      console.error("Error loading flights:", err);
      setError(
        err instanceof Error
          ? err.message
          : "Unable to load flights. Please try again."
      );
    } finally {
      setLoading(false);
    }
  }

  loadFlight();
}, [id, returnFlightId, navigate]);

  // Only seats that exist and are still open, in the order they were picked
  const selectedSeats = useMemo(() => {
    if (!flight) return [];
    return requestedSeatNos
      .map((no) => flight.seats.find((s) => s.seat_no === no && !s.taken))
      .filter((s): s is Seat => Boolean(s));
  }, [flight, requestedSeatNos]);

  const selectedReturnSeats = useMemo(() => {
    if (!returnFlight) return [];

    return requestedReturnSeatNos
      .map((no) =>
        returnFlight.seats.find(
          (seat) => seat.seat_no === no && !seat.taken
        )
      )
      .filter((seat): seat is Seat => Boolean(seat));
  }, [returnFlight, requestedReturnSeatNos]);

  const someUnavailable =
    flight !== null && selectedSeats.length !== requestedSeatNos.length;

  const returnSeatsUnavailable =
  isRoundTrip &&
  returnFlight !== null &&
  selectedReturnSeats.length !== requestedReturnSeatNos.length;

  const invalidRoundTrip =
    isRoundTrip &&
    (
      !returnFlight ||
      requestedReturnSeatNos.length === 0 ||
      requestedReturnSeatNos.length !== requestedSeatNos.length ||
      returnSeatsUnavailable
    );
  const getTraveler = (seatNo: string): Traveler =>
    travelers[seatNo] ?? { full_name: "", passport_no: "", bag: false };

  function updateTraveler(seatNo: string, changes: Partial<Traveler>) {
    setTravelers((prev) => ({
      ...prev,
      [seatNo]: { ...getTraveler(seatNo), ...changes },
    }));
  }

  const outboundFareTotal = selectedSeats.reduce(
    (sum, seat) => sum + seat.fare_cents,
    0
  );

  const returnFareTotal = selectedReturnSeats.reduce(
    (sum, seat) => sum + seat.fare_cents,
    0
  );

  const fareTotal = outboundFareTotal + returnFareTotal;

  const taxTotal =
    selectedSeats.reduce((sum, seat) => sum + taxFor(seat.fare_cents), 0) +
    selectedReturnSeats.reduce((sum, seat) => sum + taxFor(seat.fare_cents), 0);

  const bagCount = selectedSeats.filter(
    (seat) => getTraveler(seat.seat_no).bag
  ).length;

  const bagTotal = bagCount * BAG_PRICE;

  const grandTotal = fareTotal + taxTotal + bagTotal;

  function handleLogout() {
    localStorage.removeItem("token");
    localStorage.removeItem("passenger");
    localStorage.removeItem("employee")
    navigate("/login");
  }
  function handleAccount(id: string) {
  navigate(`/account/${id}`);
}


  async function preparePayment() {
  if (
  !flight ||
  selectedSeats.length === 0 ||
  someUnavailable ||
  invalidRoundTrip ||
  submitting
) {
  return;
}

  // Validate traveler details before creating a payment.
  for (const seat of selectedSeats) {
    const traveler = getTraveler(seat.seat_no);

    if (!traveler.full_name.trim() || !traveler.passport_no.trim()) {
      setSubmitError(
        `Please enter the full name and passport number for seat ${seat.seat_no}.`
      );
      return;
    }
  }

  const token = localStorage.getItem("token");

  if (!token) {
    navigate("/login");
    return;
  }

  setSubmitting(true);
  setSubmitError("");

  try {
    const response = await fetch(
      "http://localhost:8000/payments/create-intent",
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          flight_id: flight.id,
          ...(isRoundTrip && {
            return_flight_id: returnFlight!.id,
          }),
          travelers: selectedSeats.map((seat, index) => {
            const traveler = getTraveler(seat.seat_no);

            return {
              seat_no: seat.seat_no,
              ...(isRoundTrip && {
                return_seat_no: selectedReturnSeats[index].seat_no,
              }),
              full_name: traveler.full_name.trim(),
              passport_no: traveler.passport_no.trim(),
              checked_bags: traveler.bag ? 1 : 0,
            };
          }),
        }),

      }
    );

    const data = await response.json();

    if (response.status === 401) {
      handleLogout();
      return;
    }

    if (!response.ok) {
      throw new Error(data.detail || "Unable to initialize payment.");
    }

    if (!data.client_secret || !data.payment_intent_id) {
      throw new Error("The payment provider returned an invalid response.");
    }

    setPaymentIntentId(data.payment_intent_id);
    setClientSecret(data.client_secret);
  } catch (error) {
    setSubmitError(
      error instanceof Error ? error.message : "Payment setup failed."
    );
  } finally {
    setSubmitting(false);
  }
}
  async function finishBooking() {
  const token = localStorage.getItem("token");

  if (!token || !flight || !paymentIntentId) {
    navigate("/login");
    return;
  }

  setSubmitting(true);
  setSubmitError("");

  try {
    const response = await fetch("http://localhost:8000/bookings", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({
        flight_id: flight.id,
        ...(isRoundTrip && {
          return_flight_id: returnFlight!.id,
        }),
        payment_intent_id: paymentIntentId,
        travelers: selectedSeats.map((seat, index) => {
          const traveler = getTraveler(seat.seat_no);

          return {
            seat_no: seat.seat_no,
            ...(isRoundTrip && {
              return_seat_no: selectedReturnSeats[index].seat_no,
            }),
            full_name: traveler.full_name.trim(),
            passport_no: traveler.passport_no.trim(),
            checked_bags: traveler.bag ? 1 : 0,
          };
        }),
      }),
    });

    const data = await response.json();

    if (response.status === 401) {
      handleLogout();
      return;
    }

    if (!response.ok) {
      throw new Error(data.detail || "Unable to create booking.");
    }

    const accountId = getUserId();

    if (accountId === null) {
      navigate("/home");
      return;
    }

    navigate(`/account/${accountId}`);
  } catch (error) {
    setSubmitError(
      error instanceof Error ? error.message : "Unable to complete your booking."
    );
  } finally {
    setSubmitting(false);
  }
}
  const seatLabel =
    selectedSeats.length === 1
      ? `Seat ${selectedSeats[0].seat_no} (${capitalize(selectedSeats[0].tier)})`
      : `Seats ${selectedSeats.map((s) => s.seat_no).join(", ")}`;

  return (
    <div className="flex flex-col items-start rounded-lg border border-[#D1C7EB] bg-white min-h-screen w-full overflow-hidden">
      {/* Navigation Header */}
      <div className="flex py-2.5 px-4 justify-between items-center bg-[#F2EDFC] w-full">
        <p className="text-[#2E2E2E] font-inter text-xs font-bold">
          Flight Reservation System
        </p>
        <nav className="flex gap-3 text-[#737373] font-inter text-[10px]">
          <Link to="/home" className="hover:text-[#5C339E]">Home</Link>
          <Link to={`/account/${userId}`}  className="hover:text-[#5C339E]">My Account</Link>
          <button type="button" onClick={handleLogout} className="hover:text-[#5C339E]">
            Log out
          </button>
        </nav>
      </div>

      {/* Main Content */}
<div className="flex py-4 px-5 flex-col items-start gap-3 w-full max-w-[720px] mx-auto">        {loading ? (
          <p className="text-[#737373] font-inter text-[11px]">Loading booking...</p>
        ) : error || !flight ? (
          <>
            <p className="text-[#737373] font-inter text-[11px]">
              {error || "Flight not found."}
            </p>
            <Link to="/home" className="text-[#804DD9] font-inter text-[11px] font-bold hover:underline">
              ← Back to home
            </Link>
          </>
        ) : (
          requestedSeatNos.length === 0 ||
          selectedSeats.length === 0 ||
          someUnavailable ||
          invalidRoundTrip
        ) ? (
          <>
            <p className="text-[#737373] font-inter text-[11px]">
              {requestedSeatNos.length === 0
                ? "No seats were selected."
                : "One or more of the seats you picked are no longer available."}
            </p>
            <Link
              to={`/flight-details/${id}`}
              className="text-[#804DD9] font-inter text-[11px] font-bold hover:underline"
            >
              ← Back to seat selection
            </Link>
          </>
        ) : (
          <div className="flex flex-col items-start gap-3 w-full">
              <h1 className="text-[#2E2E2E] font-inter text-lg font-bold">Review &amp; pay</h1>

            <div className="flex flex-col gap-2 w-full">
            <div className="rounded-lg border border-[#D1C7EB] p-3">
              <p className="text-[#2E2E2E] font-inter text-[11px] font-bold">
                Outbound · Flight {flight.flight_no}
              </p>

              <p className="text-[#737373] font-inter text-[10px]">
                {flight.from_code} → {flight.to_code}
                {" · "}
                {formatDate(flight.depart_at, flight.from_timezone)}
                {" · "}
                {formatTime(flight.depart_at, flight.from_timezone)}
              </p>

              <p className="text-[#804DD9] font-inter text-[10px] font-bold">
                Seats: {selectedSeats.map((seat) => seat.seat_no).join(", ")}
              </p>
            </div>

            {returnFlight && (
              <div className="rounded-lg border border-[#D1C7EB] p-3">
                <p className="text-[#2E2E2E] font-inter text-[11px] font-bold">
                  Return · Flight {returnFlight.flight_no}
                </p>

                <p className="text-[#737373] font-inter text-[10px]">
                  {returnFlight.from_code} → {returnFlight.to_code}
                  {" · "}
                  {formatDate(returnFlight.depart_at, returnFlight.from_timezone)}
                  {" · "}
                  {formatTime(returnFlight.depart_at, returnFlight.from_timezone)}
                </p>

                <p className="text-[#804DD9] font-inter text-[10px] font-bold">
                  Seats: {selectedReturnSeats.map((seat) => seat.seat_no).join(", ")}
                </p>
              </div>
            )}
          </div>

            {/* Traveler details, one block per seat */}
            {selectedSeats.map((seat, index) => {
              const t = getTraveler(seat.seat_no);
              return (
                <div key={seat.id} className="flex flex-col gap-2 w-full">
                  {selectedSeats.length > 1 && (
                    <p className="text-[#2E2E2E] font-inter text-[11px] font-bold">
                      Traveler {index + 1} · Seat {seat.seat_no} ({capitalize(seat.tier)})
                    </p>
                  )}

                  <div className="flex flex-wrap gap-2 w-full">
                    <label className="flex flex-col items-start gap-1 flex-[2] min-w-[200px]">
                      <span className="text-[#737373] font-inter text-[10px]">Full name</span>
                      <input
                        type="text"
                        required
                        placeholder="As shown on passport"
                        value={t.full_name}
                        onChange={(e) => updateTraveler(seat.seat_no, { full_name: e.target.value })}
                        className={inputClass}
                      />
                    </label>

                    <label className="flex flex-col items-start gap-1 flex-1 min-w-[140px]">
                      <span className="text-[#737373] font-inter text-[10px]">Passport #</span>
                      <input
                        type="text"
                        required
                        value={t.passport_no}
                        onChange={(e) => updateTraveler(seat.seat_no, { passport_no: e.target.value })}
                        className={inputClass}
                      />
                    </label>
                  </div>

                  <label className="flex items-center gap-1.5 text-[#2E2E2E] font-inter text-[10px] cursor-pointer">
                    <input
                      type="checkbox"
                      checked={t.bag}
                      onChange={(e) => updateTraveler(seat.seat_no, { bag: e.target.checked })}
                      className="accent-[#5C339E]"
                    />
                    Add a checked bag (+{money(BAG_PRICE)})
                  </label>
                </div>
              );
            })}

            {/* Fare breakdown */}
            <div className="flex flex-col gap-1 w-full rounded-lg border border-[#D1C7EB] bg-white p-3 text-[#2E2E2E] font-inter text-[11px]">
              <p className="font-bold">Outbound</p>
              {selectedSeats.map((seat) => (
                <div key={seat.id} className="flex justify-between">
                  <span>
                    Seat {seat.seat_no} fare ({capitalize(seat.tier)})
                  </span>
                  <span>{money(seat.fare_cents)}</span>
                </div>
              ))}

              {isRoundTrip && (
                <>
                  <div className="mt-2 border-t border-[#D1C7EB] pt-2">
                    <p className="font-bold">Return</p>
                  </div>

                  {selectedReturnSeats.map((seat) => (
                    <div key={seat.id} className="flex justify-between">
                      <span>
                        Seat {seat.seat_no} fare ({capitalize(seat.tier)})
                      </span>
                      <span>{money(seat.fare_cents)}</span>
                    </div>
                  ))}
                </>
              )}

              <div className="mt-2 border-t border-[#D1C7EB] pt-2 flex justify-between">
                <span>Subtotal</span>
                <span>{money(fareTotal)}</span>
              </div>

              <div className="flex justify-between">
                <span>Taxes &amp; fees</span>
                <span>{money(taxTotal)}</span>
              </div>

              {bagCount > 0 && (
                <div className="flex justify-between">
                  <span>Checked bag{bagCount > 1 ? `s (${bagCount})` : ""}</span>
                  <span>{money(bagTotal)}</span>
                </div>
              )}

              <div className="mt-2 border-t border-[#D1C7EB] pt-2 flex justify-between font-bold">
                <span>Total</span>
                <span>{money(grandTotal)}</span>
              </div>
            </div>

            <p className="text-[#737373] font-inter text-[10px]">
              Cancellation policy: full refund up to 24h after booking; 80% refund until 48h
              before departure.
            </p>

            {/* Stripe payment */}
            <div className="flex flex-col items-start gap-2 w-full">
              <span className="text-[#737373] font-inter text-[10px]">
                Payment
              </span>

              {!clientSecret ? (
                <button
                  type="button"
                  onClick={preparePayment}
                  disabled={submitting}
                  className="cursor-pointer flex py-[7px] px-3.5 justify-center items-center rounded bg-[#5C339E] text-white font-inter text-[11px] font-bold hover:bg-[#48277D] disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {submitting
                    ? "Preparing payment..."
                    : `Continue to payment · ${money(grandTotal)}`}
                </button>
              ) : (
                <div className="w-full">
                  <Elements
                    stripe={stripePromise}
                    options={{ clientSecret }}
                  >
                    <StripeCheckout onSuccess={finishBooking} />
                  </Elements>
                </div>
              )}

              <p className="text-[#737373] font-inter text-[10px]">
                Test mode: Use 4242 4242 4242 4242 with any future expiry date and CVC.
              </p>
            </div>
            <Link
              to={`/flight-details/${id}`}
              className="text-[#804DD9] font-inter text-[10px] font-bold hover:underline"
            >
              ← Change seats
            </Link>
          </div>
        )}
      </div>
    </div>
  );
}