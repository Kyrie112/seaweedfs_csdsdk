#!/usr/bin/perl
use strict;
use warnings;

my $file = $ARGV[0] // '-';
open(my $fh, '<', $file) or die "cannot open $file: $!";
binmode($fh);

my $carry = '';
my $sum = 0;
my $mask = unpack('Q<', "\xff" x 8);
while (read($fh, my $chunk, 1 << 20)) {
    $carry .= $chunk;
    while (length($carry) >= 8) {
        my $word = unpack('Q<', substr($carry, 0, 8, ''));
        $sum = ($sum + $word) & $mask;
    }
}

if (length($carry) > 0) {
    $carry .= "\0" x (8 - length($carry));
    my $word = unpack('Q<', $carry);
    $sum = ($sum + $word) & $mask;
}

close($fh);
print "$sum\n";
