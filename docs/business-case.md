# What happened to 1,200 billed bottles?

Indus Distribution needs to promise stock to customers and explain a short delivery to its supplier. The two decisions use different numbers. In the [local guided demo](../demo/README.md), invoice **INV-PK-001** ends with **928 bottles available for dispatch** and **PKR 20,000 for supplier review**. All parties, goods and prices are fictional. Prices are illustrative and differ between the project's examples, even for the same product code.

## Reconcile the delivery

Mehran Beverages bills 100 cartons of 12 bottles. At PKR 500 per bottle the invoice is PKR 600,000. Karachi Central starts empty. Recording the bill creates no physical stock.

| Event | Sellable | Held | On site | Pending | Confirmed missing | Potential exposure (PKR) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Invoice | 0 | 0 | 0 | 1,200 | 0 | 0 |
| GR-1 · 60 cartons | 708 | 12 | 720 | 480 | 0 | 6,000 |
| GR-2 · 38 cartons | 1,160 | 16 | 1,176 | 24 | 0 | 8,000 |
| Delivery closed | 1,160 | 16 | 1,176 | 0 | 24 | 20,000 |
| SO-1 · dispatch | 920 | 16 | 936 | 0 | 24 | 20,000 |
| RT-1 · inspection | 928 | 18 | 946 | 0 | 24 | 20,000 |

In GR-1 the 12 damaged bottles are **included** in the physical count of 720. GR-2 adds 456 bottles, including four damaged, so 452 more can be sold. Damage counts toward potential exposure as soon as the warehouse records it. The remaining two cartons could still arrive.

![Receipt preview converting 60 cartons to 720 bottles, including 12 damaged and 708 sellable](images/receiving-preview.png)

Once the supplier confirms completion, the operator closes the delivery. The warehouse count stays at 1,176. Purchasing can now explain the full difference between 1,200 billed and 1,160 sellable.

- The warehouse holds 16 damaged bottles from the supplier. At PKR 500 each they represent **PKR 8,000**.
- Another 24 bottles never arrived. The confirmed shortage represents **PKR 12,000**.
- **PKR 20,000** is potential exposure, meaning the invoice value of goods that arrived damaged or not at all. It is an amount to review with the supplier. No claim, credit, compensation or recovered cash has been recorded.

![Closed invoice showing 16 damaged, 24 missing and the two components of PKR 20,000](images/supplier-reconciliation.png)

## Follow the sale and return

SO-1 dispatches 20 cartons, or 240 bottles, at PKR 600 each. **PKR 144,000** is gross sale value, the selling price of the goods dispatched. It does not show cash collected, profit or accounting revenue.

Of ten returned bottles, inspection puts eight back on sale and two on hold. The customer can still return up to **230** bottles against that sale line. The return changes stock only. It does not reduce the recorded sale value or pay a refund.

Check the closing position three ways.

| Check | Calculation |
| --- | --- |
| Available for dispatch | 1,160 − 240 + 8 = **928** |
| Held and unavailable | 16 inbound + 2 customer returns = **18** |
| Countable on site | 1,176 − 240 + 10 = **946**, also 928 + 18 |

The two newly held bottles came from the customer. Supplier exposure stays **PKR 20,000**.

![Customer return RT-1 linked to SO-1 with eight restocked, two held and 230 still returnable](images/customer-returns.png)

## What this example leaves out

- **Extra goods.** A receipt above the billed quantity is rejected. Promotional or free goods can be received only if the supplier's invoice lists them, for example as a zero-price line.
- **Tax and other charges.** Amounts use the unit prices entered. Tax, discounts and freight are not calculated.
- **What happens to held goods.** Damaged stock stays on hold. Releasing it, writing it off or returning it to the supplier is not supported yet.
- **Claims and payments.** Agreeing a claim with the supplier, receiving a credit and paying a customer refund all happen outside the application.

## Five-minute presentation

Start a fresh guided manager run. Review each sample before confirming it.

| Time | Show | Ask the audience |
| --- | --- | --- |
| 0:00–0:45 | **Purchasing** · Load the sample invoice. Check the empty stock position. | Can we promise a customer those 1,200 bottles yet? |
| 0:45–2:00 | **Receiving** · Preview 60 cartons with 12 damaged. Post both deliveries separately. | Why are 24 bottles still pending? |
| 2:00–3:00 | **Close delivery** · Compare the two amounts in supplier reconciliation. | Which units are physically here, and which never arrived? |
| 3:00–4:00 | **Sales** · Post the sample dispatch of 240 bottles. | How many can we still sell? |
| 4:00–5:00 | **Customer returns** · Inspect ten. Open **Overview** and trace RT-1 in **Stock movements**. | Why do we hold 18 bottles while only 16 count as inbound damage? |

[View the final overview at mobile width](images/mobile-overview.png) · [See the automated scenario](../integration/test_operational_demo.py) · [Return to the project](../README.md)
