#pragma once

int send_input(void);
int notify_input(int connection, int handle, unsigned char *value, int length);
void finish_input(int result);

#ifdef HOST_TEST
unsigned int read_axis(unsigned int address);
unsigned int read_buttons(unsigned int address);
#endif
