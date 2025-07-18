# Copyright 2017 Tecnativa - Vicent Cubells
# Copyright 2020 Tecnativa - David Vidal
# Copyright 2021 Tecnativa - Víctor Martínez
# Copyright 2015-2024 Tecnativa - Pedro M. Baeza
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError


class HrExpense(models.Model):
    _inherit = "hr.expense"

    sheet_id_state = fields.Selection(related="sheet_id.state", string="Sheet state")
    
    invoice_id = fields.Many2one(
        comodel_name="account.move",
        string="Vendor Bill",
        domain=[
            ("move_type", "=", "in_invoice"),
            ("state", "=", "posted"),
            ("payment_state", "=", "not_paid"),
            ("expense_ids", "=", False),
        ],
        copy=False,
    )
    transfer_move_ids = fields.One2many(
        comodel_name="account.move",
        inverse_name="source_invoice_expense_id",
    )
    # This field has been added to reintroduce tracking for the amount due on each
    # expense, a feature that existed in previous versions. The tracking is necessary
    # to accurately reflect the payment state of the expense sheet.
    amount_residual = fields.Monetary(
        string="Amount Due", compute="_compute_amount_residual", store=True
    )

    def _prepare_invoice_values(self):
        """Preparar valores para crear factura desde gasto"""
        if not self.vendor_id:  # Usar vendor_id en lugar de partner_id
            raise UserError(_("Debe seleccionar un proveedor para crear la factura."))
            
        return {
            'move_type': 'in_invoice',
            'partner_id': self.vendor_id.id,  # Usar vendor_id
            'invoice_date': self.date,
            'ref': self.name or 'Gasto',
            'invoice_line_ids': [(0, 0, {
                'product_id': self.product_id.id if self.product_id else False,
                'name': self.name or 'Gasto',
                'quantity': self.quantity or 1,
                'price_unit': self.total_amount_currency,
                'account_id': self.account_id.id if self.account_id else False,
                'tax_ids': [(6, 0, self.tax_ids.ids)] if self.tax_ids else [],
            })],
        }

    def _prepare_own_account_transfer_move_vals(self):
        self.ensure_one()
        self = self.with_company(self.company_id)
        # TODO: Allow to select a specific journal
        journal = self.env["account.journal"].search(
            [
                ("company_id", "=", self.company_id.id),
                ("type", "=", "general"),
            ],
            limit=1,
        )
        employee_partner = self.employee_id.sudo().work_contact_id
        invoice_partner = self.invoice_id.partner_id
        ap_lines = self.invoice_id.line_ids.filtered(
            lambda x: x.display_type == "payment_term"
        )
        amount_invoice = sum(ap_lines.mapped("credit"))
        return {
            "journal_id": journal.id,
            "move_type": "entry",
            "name": "/",
            "date": self.date,
            "ref": self.name,
            "source_invoice_expense_id": self.id,
            "expense_sheet_id": self.sheet_id.id,
            "line_ids": [
                Command.create(
                    {
                        "account_id": ap_lines.account_id[:1].id,
                        "partner_id": invoice_partner.id,
                        "debit": amount_invoice,
                    }
                ),
                Command.create(
                    {
                        "account_id": employee_partner.property_account_payable_id.id,
                        "partner_id": employee_partner.id,
                        "credit": amount_invoice,
                    }
                ),
            ],
        }

    def action_expense_create_invoice(self):
        """Crear factura de proveedor desde gasto"""
        # Verificar que hay proveedor seleccionado
        if not self.vendor_id:
            raise UserError(_("Debe seleccionar un proveedor antes de crear la factura."))
        
        # Preparar datos básicos de la factura
        invoice_vals = {
            'move_type': 'in_invoice',
            'partner_id': self.vendor_id.id,  # DIRECTO: Partner del gasto
            'invoice_date': self.date,
            'ref': self.name or 'Gasto',
            'invoice_line_ids': [(0, 0, {
                'product_id': self.product_id.id if self.product_id else False,
                'name': self.name or 'Gasto',
                'quantity': self.quantity or 1,
                'price_unit': self.total_amount_currency,
                'account_id': self.account_id.id if self.account_id else False,
                'tax_ids': [(6, 0, self.tax_ids.ids)] if self.tax_ids else [],
            })],
        }
        
        # Agregar términos de pago del proveedor si los tiene
        if self.vendor_id.property_supplier_payment_term_id:
            invoice_vals['invoice_payment_term_id'] = self.vendor_id.property_supplier_payment_term_id.id
        
        # Agregar posición fiscal del proveedor si la tiene
        if self.vendor_id.property_account_position_id:
            invoice_vals['fiscal_position_id'] = self.vendor_id.property_account_position_id.id
        
        # Crear la factura
        invoice = self.env['account.move'].create(invoice_vals)
        
        # Copiar adjuntos del gasto a la factura
        attachments = self.env['ir.attachment'].search([
            ('res_model', '=', self._name),
            ('res_id', '=', self.id)
        ])
        for attachment in attachments:
            attachment.copy({
                'res_model': 'account.move',
                'res_id': invoice.id
            })
        
        # Actualizar el gasto con la factura creada
        self.write({
            'invoice_id': invoice.id,
            'quantity': 1,
            'tax_ids': [(6, 0, [])],  # Limpiar impuestos del gasto
            'price_unit': invoice.amount_total,
        })
        
        return {
            'type': 'ir.actions.act_window',
            'name': 'Factura de Proveedor',
            'res_model': 'account.move',
            'res_id': invoice.id,
            'view_mode': 'form',
            'target': 'current',
        }

    @api.constrains("invoice_id")
    def _check_invoice_id(self):
        for expense in self:  # Only non binding expense
            if (
                not expense.sheet_id
                and expense.invoice_id
                and expense.invoice_id.state != "posted"
            ):
                raise UserError(_("Vendor bill state must be Posted"))

    @api.onchange("invoice_id")
    def _onchange_invoice_id(self):
        """Assure quantity is 1 if an invoice is set for having proper totals, and
        the rest of the fields that are not computed writable, avoiding to ud
        """
        if self.invoice_id:
            self.quantity = 1
            self.name = self.name.split(" | ")[0].strip()
            self.name = "{} | {}".format(self.name or "", self.invoice_id.name)
            self.date = self.invoice_id.date
            # Update vendor_id from invoice
            if self.invoice_id.partner_id:
                self.vendor_id = self.invoice_id.partner_id
            if self.invoice_id.company_id != self.company_id:
                # for avoiding to trigger dependent computes
                self.company_id = self.invoice_id.company_id.id

    # tax_ids put as dependency for assuring this is computed after setting tax_ids
    @api.depends("invoice_id", "tax_ids")
    def _compute_price_unit(self):
        with_invoice = self.filtered("invoice_id")
        for record in with_invoice:
            record.price_unit = record.invoice_id.amount_total
        return super(HrExpense, self - with_invoice)._compute_price_unit()

    # tax_ids put as dependency for assuring this is computed after setting tax_ids
    @api.depends("invoice_id", "tax_ids")
    def _compute_total_amount_currency(self):
        with_invoice = self.filtered("invoice_id")
        for record in with_invoice:
            record.total_amount_currency = record.invoice_id.amount_total
        return super(HrExpense, self - with_invoice)._compute_total_amount_currency()

    @api.depends("invoice_id")
    def _compute_currency_id(self):
        with_invoice = self.filtered("invoice_id")
        for record in with_invoice:
            record.currency_id = record.invoice_id.currency_id.id
        return super(HrExpense, self - with_invoice)._compute_currency_id()

    @api.depends("invoice_id")
    def _compute_tax_ids(self):
        with_invoice = self.filtered("invoice_id")
        for record in with_invoice:
            record.tax_ids = [(5,)]
        return super(HrExpense, self - with_invoice)._compute_tax_ids()

    @api.depends(
        "transfer_move_ids.line_ids.amount_residual",
        "transfer_move_ids.line_ids.amount_residual_currency",
    )
    def _compute_amount_residual(self):
        """Compute the amount residual for expenses paid by employee with invoices."""
        for rec in self:
            if not rec.currency_id or rec.currency_id == rec.company_currency_id:
                residual_field = "amount_residual"
            else:
                residual_field = "amount_residual_currency"
            payment_term_lines = rec.transfer_move_ids.sudo().line_ids.filtered(
                lambda x: x.account_type in ("asset_receivable", "liability_payable")
            )
            rec.amount_residual = -sum(payment_term_lines.mapped(residual_field))
