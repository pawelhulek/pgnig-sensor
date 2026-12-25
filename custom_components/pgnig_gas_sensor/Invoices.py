"""Invoices from Orlen EBOK."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .parsing import optional, parse_list, present, required, to_datetime


@dataclass
class InvoicesList:
    number: str
    date: datetime
    sell_date: datetime | None
    gross_amount: float | None
    amount_to_pay: float
    wear: float
    wear_kwh: float
    wear_m3: float
    paying_deadline_date: datetime | None
    start_date: datetime | None
    end_date: datetime | None
    is_paid: bool
    id_pp: str
    type: str | None
    temp_type: str | None
    days_remaining_to_deadline: int
    has_iban: bool | None
    iban: str
    status: str | None
    pdf_exists: bool | None
    is_interest_note: bool | None
    is_credit_note: bool
    color: str | None
    agreement_name: str | None
    agreement_number: str | None
    is_additional_agreement: bool | None
    agreement_end_date: datetime | None
    agreement_expired: bool | None
    pdf_print_allowed: bool | None
    payment_process_allowed: bool | None
    agreement_has_card: bool | None
    automatic_payment_date: datetime | None
    is_insurance_policy: bool | None
    is_lawyer_agreement: bool | None

    @staticmethod
    def from_dict(obj: Mapping[str, Any]) -> InvoicesList:
        return InvoicesList(
            number=optional(obj, "Number", str) or "",
            date=required(obj, "Date", to_datetime),
            sell_date=optional(obj, "SellDate", to_datetime),
            gross_amount=optional(obj, "GrossAmount", float),
            amount_to_pay=optional(obj, "AmountToPay", float) or 0.0,
            wear=optional(obj, "Wear", float) or 0.0,
            wear_kwh=optional(obj, "WearKWH", float) or 0.0,
            wear_m3=optional(obj, "WearM3", float) or 0.0,
            paying_deadline_date=optional(obj, "PayingDeadlineDate", to_datetime),
            start_date=optional(obj, "StartDate", to_datetime),
            end_date=optional(obj, "EndDate", to_datetime),
            is_paid=present(obj, "IsPaid", bool, False),
            id_pp=present(obj, "IdPP", str, ""),
            type=optional(obj, "Type", str),
            temp_type=optional(obj, "TempType", str),
            days_remaining_to_deadline=optional(obj, "DaysRemainingToDeadline", int)
            or 0,
            has_iban=optional(obj, "HasIban", bool),
            iban=optional(obj, "Iban", str) or "",
            status=optional(obj, "Status", str),
            pdf_exists=optional(obj, "PdfExists", bool),
            is_interest_note=optional(obj, "IsInterestNote", bool),
            is_credit_note=optional(obj, "IsCreditNote", bool) or False,
            color=optional(obj, "Color", str),
            agreement_name=optional(obj, "AgreementName", str),
            agreement_number=optional(obj, "AgreementNumber", str),
            is_additional_agreement=optional(obj, "IsAdditionalAgreement", bool),
            agreement_end_date=optional(obj, "AgreementEndDate", to_datetime),
            agreement_expired=optional(obj, "AgreementExpired", bool),
            pdf_print_allowed=optional(obj, "PDFPrintAllowed", bool),
            payment_process_allowed=optional(obj, "PaymentProcessAllowed", bool),
            agreement_has_card=optional(obj, "AgreementHasCard", bool),
            automatic_payment_date=optional(obj, "AutomaticPaymentDate", to_datetime),
            is_insurance_policy=optional(obj, "IsInsurancePolicy", bool),
            is_lawyer_agreement=optional(obj, "IsLawyerAgreement", bool),
        )


@dataclass
class Invoices:
    has_non_paid_forecast: bool | None
    allow_load_after30_days: bool | None
    allow_load_after30_days_filter: bool | None
    invoices_list: list[InvoicesList]
    code: int | None
    message: str | None
    display_to_end_user: bool | None
    end_user_message: str | None
    token_expire_date: datetime | None
    token_expire_date_utc: datetime | None


def invoices_from_dict(reply: Any) -> Invoices:
    return Invoices(
        invoices_list=parse_list(reply, "InvoicesList", InvoicesList.from_dict),
        has_non_paid_forecast=optional(reply, "HasNonPaidForecast", bool),
        allow_load_after30_days=optional(reply, "AllowLoadAfter30Days", bool),
        allow_load_after30_days_filter=optional(
            reply, "AllowLoadAfter30DaysFilter", bool
        ),
        code=optional(reply, "Code", int),
        message=optional(reply, "Message", str),
        display_to_end_user=optional(reply, "DisplayToEndUser", bool),
        end_user_message=optional(reply, "EndUserMessage", str),
        token_expire_date=optional(reply, "TokenExpireDate", to_datetime),
        token_expire_date_utc=optional(reply, "TokenExpireDateUtc", to_datetime),
    )
