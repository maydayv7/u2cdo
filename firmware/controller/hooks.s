	.section .ringhook, "ax"
	tjl	ring_tick

	.section .vhooka, "ax"
	tjl	battery_vendor_a
	.section .vhookb, "ax"
	tjl	battery_vendor_b

	.section .hgamea, "ax"
	tjl	game_motor
	.section .hgameb, "ax"
	tjl	game_motor
	.section .hbuzza, "ax"
	tjl	connect_buzz
	.section .hbuzzb, "ax"
	tjl	connect_buzz

	.section .hstickl, "ax"
	tjl	stick_left
	.section .hstickr, "ax"
	tjl	stick_right

	.section .hscan, "ax"
	tjl	scan_hook

	.section .hidletask, "ax"
	tjl	idle_task
	.section .hunplug, "ax"
	tjl	unplug_task
	.section .hota, "a"
	.word	no_write + 1

	.section .hsweep, "ax"
	tjl	two_sweeps

	.section .resthook, "ax"
	tjl	rest_main_poll
	.section .hpcta, "ax"
	tj	. + 10
	.section .hpctb, "ax"
	tjl	battery_pct
	.section .hstall, "ax"
	tjl	stall_hook

	.section .hidle, "ax"
	tjl	idle_limit
	.section .text.idle_limit, "ax"
	.global idle_limit
idle_limit:
	tloadrh	r2, [r4, #0]
	tloadr	r3, .Lidle_var
	tloadrh	r3, [r3, #0]
	tcmp	r3, #0
	tjne	.Lidle_done
	tloadr	r3, .Lidle_stock
.Lidle_done:
	tjex	lr
	.align	2
.Lidle_var:
	.word	0x8416ce
.Lidle_stock:
	.word	8999
