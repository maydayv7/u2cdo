#pragma once

int ignore_output(const unsigned char *packet);
int bounded_rumble(const unsigned char *packet);
void motor_set(unsigned int strong, unsigned int weak, unsigned int ticks);
